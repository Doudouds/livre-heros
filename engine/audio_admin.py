"""Catalogue et tâches du panneau PC, sans charger les modèles de voix."""
import copy
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import wave

from audio.pronunciation import pronunciation_identity
from audio.tts_batch import (atomic_json, atomic_wave, batch_lock, digest, early_recovery_parts, file_hash, read_wave,
                             receipt_matches, receipt_path, recovery_parts, split_linguistic)
from audio.take_history import HISTORY_LIMIT, list_takes
from audio.take_tones import effective_spans, receipt_tones
from engine.content import Content, ROOT
from engine.task_log import read_task_log_tail
from tools.generate_faithful_audio import assemble
from tools.generate_story_audio import parser, plans_for_book


def read_optional(path):
    try:
        value = Content.read(path)
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}


def within(root, path):
    result = Path(path).resolve()
    if not result.is_relative_to(Path(root).resolve()):
        raise ValueError('Ce chemin sort du projet.')
    return result


def audio_job_progress(state, log):
    """Progression des fichiers et de la sous-étape audio actuellement active."""
    if state.get('intent',{}).get('kind') != 'audio':
        return None
    commands = state.get('commands',[])
    if not commands:
        return None
    totals = [max(1,int(spec.get('progress_total',1))) for spec in commands]
    total = sum(totals)
    status = state.get('status')
    if status == 'succeeded':
        return dict(percent=100,completed=total,total=total,current='')
    index = min(max(0,int(state.get('command_index',0))),len(commands)-1)
    completed = sum(totals[:index])
    lines = log.splitlines()
    marker = f'--- audio {index+1}/{len(commands)} ---'
    marker_positions = [n for n,line in enumerate(lines) if line.strip().lower()==marker]
    if marker_positions:
        lines = lines[marker_positions[-1]+1:]
    current_total = totals[index]
    terminal = any(line.startswith('Terminé :') for line in lines)
    segment = None
    portion = None
    chunk = None
    sampling = None
    stage = ''
    for line in lines:
        clean = line.strip()
        match = re.match(r'^Segment (\d+)/(\d+)\s*\|',clean)
        if match and int(match.group(2)) == current_total:
            segment = int(match.group(1))
            sampling = None
            stage = 'Préparation du segment'
        match = re.match(r'^Portion (\d+)/(\d+)\s*\|',clean)
        if match:
            portion = (int(match.group(1)),int(match.group(2)))
            sampling = None
            stage = 'Préparation de la portion'
        match = re.match(r'^Chunk (\d+)/(\d+)\s*\|',clean)
        if match:
            chunk = (int(match.group(1)),int(match.group(2)))
            sampling = None
            stage = 'Synthèse de la portion'
        match = re.search(r'Sampling:\s*(\d+)%',clean)
        if match:
            sampling = int(match.group(1))
            stage = 'Synthèse Chatterbox'
        lowered = clean.lower()
        if 'préparation des modèles locaux' in lowered:
            sampling = None
            stage = 'Préparation des modèles locaux'
        elif 'chargement de chatterbox' in lowered:
            sampling = None
            stage = 'Chargement de Chatterbox'
        elif 'chargement de whisper medium' in lowered:
            sampling = None
            stage = 'Contrôle par Whisper Medium'
        elif 'contrôle du segment entier' in lowered or 'contrôle de la narration complète' in lowered:
            sampling = None
            stage = 'Vérification du segment'
    current = ''
    if terminal:
        completed += current_total
    elif segment is not None:
        completed += segment-1
        mode = commands[index].get('progress_mode')
        parts = [(f'{mode} · ' if mode else '')+f'Segment {segment}/{current_total} en cours']
        if portion:
            parts.append(f'portion {portion[0]}/{portion[1]}')
        if chunk:
            parts.append(f'bloc {chunk[0]}/{chunk[1]}')
        current = ' · '.join(parts)
    if sampling is not None:
        stage += f' · bloc à {sampling} %'
        if chunk:
            stage += f' ({chunk[0]}/{chunk[1]})'
    percent = min(99,(completed*100)//total) if status=='running' else min(100,(completed*100)//total)
    return dict(percent=percent,completed=min(completed,total),total=total,current=current,
                stage=stage,stage_percent=sampling)


@dataclass(frozen=True)
class PortionPreview:
    paths: tuple[Path, ...]
    text: str
    complete: bool = True
    pause_ms: int = 0


class AudioInventory:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.cache = {}

    def books(self):
        return {key:book for key,book in Content(self.root).books.items() if book.get('audio_tagged_version') == 1}

    def rows(self, book_id, automatic=False):
        content = Content(self.root)
        if book_id not in self.books():
            raise ValueError('Ce conte doit d’abord être préparé et balisé.')
        args = parser().parse_args(['--book',book_id]+(['--automatic'] if automatic else []))
        configured = content.config.get('book_audio_roots',{}).get(book_id)
        if not configured:
            raise ValueError('Le dossier audio de ce conte n’est pas configuré.')
        args.output_dir = within(self.root,self.root/configured)
        voice = file_hash(self.root/'chatterbox/Recording.wav')
        state = read_optional(self.root/'reports'/book_id/('automatic/generation_status.json' if automatic else 'generation_status.json'))
        records = {r['segment_id']:r for r in state.get('segments',[])}
        latest = read_optional(self.root/'reports/admin/last_job.json')
        if latest.get('intent',{}).get('book_id') == book_id:
            for spec in latest.get('commands',[]):
                if ('--automatic' in spec.get('command',[])) != automatic or not spec.get('report'):
                    continue
                try:
                    targeted = read_optional(within(self.root,spec['report']))
                    records.update({r['segment_id']:r for r in targeted.get('segments',[])})
                except ValueError:
                    continue
        result = []
        for plan in plans_for_book(args,content):
            scene = next(s for s in content.books[book_id]['scenes'] if s['id'] == plan['scene_id'])
            variant = 'Début du conte' if scene['rank'] == 1 else 'Choix 1'
            if not automatic and scene['rank'] > 1:
                previous = content.books[book_id]['scenes'][scene['rank']-2]
                variant = next(('Après le choix '+str(i+1) for i,c in enumerate(previous['choices'])
                                if plan['text'].startswith(c['consequence'])),'Variante')
            elif automatic:
                variant = 'Sans choix'
            status,reason,seconds = self.inspect(plan,voice)
            record = records.get(plan['segment_id'],{})
            if status == 'missing' and record.get('status') in ('failed','needs_synthesis'):
                status,reason = 'failed',record.get('error','Dernière tentative refusée.')
            elif status == 'ready' and record.get('status') == 'failed':
                reason += ' Dernière tentative refusée ; la prise actuelle est conservée.'
            result.append(dict(plan=plan,rank=scene['rank'],variant=variant,status=status,
                               reason=reason,seconds=seconds,automatic=automatic,
                               voice_spans=self.voice_spans(plan)))
        return result

    def voice_spans(self, plan):
        try:
            proof = read_optional(receipt_path(plan['output_file']))
            palette = Content.read(self.root/'audio/emotion_profiles.json')['profiles']
            return effective_spans(plan,receipt_tones(plan,proof,palette),palette)
        except (OSError,ValueError,KeyError,TypeError):
            return plan['spans']

    def inspect(self, plan, voice):
        target = within(self.root,plan['output_file'])
        if not target.is_file():
            return 'missing','Aucun audio produit pour cette variante.',0
        proof_path = receipt_path(target)
        try:
            signature = (target.stat().st_mtime_ns,target.stat().st_size,proof_path.stat().st_mtime_ns,
                         voice,digest(plan))
        except OSError:
            return 'invalid','Reçu de vérification absent.',0
        if self.cache.get(str(target),())[0:1] == (signature,):
            return self.cache[str(target)][1]
        try:
            proof = Content.read(proof_path)
            if not receipt_matches(target,proof['identity']):
                raise ValueError('Fichier audio incomplet ou empreinte différente du reçu.')
            if proof.get('voice_sha256') != voice or proof.get('text') != plan['text']:
                raise ValueError('La référence vocale ou le texte a changé : cette série doit être vérifiée.')
            check = proof.get('verification',{})
            if not check.get('passed') or not check.get('final_review_required') or check.get('review_verifier') != 'Whisper Medium':
                raise ValueError('Vérification finale des paroles requise.')
            if plan['spans'][0].get('role') == 'introduction' and not check.get('introduction_verification',{}).get('passed'):
                raise ValueError('Annonce du titre et de l’auteur à vérifier.')
            parts = proof.get('components',[])
            if len(parts) != len(plan['spans']):
                raise ValueError('Découpage vocal différent du texte actuel.')
            palette = Content.read(self.root/'audio/emotion_profiles.json')['profiles']
            spans = effective_spans(plan,receipt_tones(plan,proof,palette),palette)
            recipes = []
            for span,part in zip(spans,parts):
                component = within(self.root,part['file'])
                recipe = Content.read(component.parent.parent/'recipe.json')
                if recipe['palette_sha256'] != plan['palette_sha256'] or recipe['parameters'] != span['parameters'] or part['emotion'] != span['emotion']:
                    raise ValueError('Les profils émotionnels ont changé.')
                recipes.append(recipe)
            recipe = recipes[0]
            profile = digest(dict(plan=plan,voice=voice,model=recipe['model'],environment=recipe['environment'],
                                  threads=recipe['torch_threads'],pipeline='faithful-styled-v1'))
            identity = digest(dict(profile=profile,text=plan['text'],segment_id=plan['segment_id']))
            if proof['identity'] != identity:
                raise ValueError('Voix ou réglages différents de cette variante.')
            pcm = read_wave(target)
            if pcm.frames[:pcm.sample_rate*2] != b'\0'*(pcm.sample_rate*2):
                raise ValueError('Seconde de silence initial absente.')
            result = 'ready','Audio vérifié et prêt à écouter.',proof['seconds']
        except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
            result = 'invalid',str(exc),0
        self.cache[str(target)] = signature,result
        return result

    def approve_previews(self, book_id):
        first = [self.rows(book_id,mode)[0] for mode in (False,True)]
        if any(row['status']!='ready' for row in first):
            raise ValueError('Les premiers audios des deux modes doivent être générés et vérifiés.')
        proof = dict(book=digest(Content(self.root).books[book_id]),
                     voice=file_hash(self.root/'chatterbox/Recording.wav'),
                     palette=file_hash(self.root/'audio/emotion_profiles.json'),
                     files={row['plan']['output_file']:file_hash(row['plan']['output_file']) for row in first})
        atomic_json(self.root/'reports/admin/approvals'/(book_id+'.json'),proof)

    def previous_versions(self, plan):
        return [Path(v['file']) for v in self.takes(plan) if not v['current']]

    def takes(self, plan):
        current = read_optional(receipt_path(plan['output_file']))
        identity = current.get('identity','')
        if not identity or len(identity)!=64 or any(c not in '0123456789abcdef' for c in identity):
            return []
        cache = self.root/'audio/experiments'/plan['book']/'cache'
        return list_takes(cache,plan['output_file'],identity)[:HISTORY_LIMIT]

    def portion_file(self, plan, number):
        proof = read_optional(receipt_path(plan['output_file']))
        if not receipt_matches(plan['output_file'],proof.get('identity')) or not 1 <= number <= len(proof.get('components',[])):
            raise ValueError('Ce segment ou cette portion n’est plus disponible.')
        return self._checked_component(proof['components'][number-1])

    def _checked_component(self, part):
        path = within(self.root,part.get('component',part.get('file','')))
        component = read_optional(receipt_path(path))
        if (file_hash(path)!=part['sha256'] or not component.get('verification',{}).get('passed') or
                not receipt_matches(path,component.get('identity'))):
            raise ValueError('La portion a changé ou son reçu est absent.')
        return path

    def portion_attempt(self, plan, number, recorded=None):
        """Find an admin preview, including a rejected block from a first generation."""
        if not 1 <= number <= len(plan['spans']):
            return None
        span = plan['spans'][number-1]
        if recorded and recorded.get('text') == span['text']:
            if recorded.get('component'):
                try:
                    return PortionPreview((self._checked_component(recorded),),span['text'])
                except (OSError,ValueError,KeyError):
                    pass
            span = recorded

        cache = within(self.root,self.root/'audio/experiments'/plan['book']/'cache')
        voice = file_hash(self.root/'chatterbox/Recording.wav')
        rules = span.get('pronunciations',[])
        pronunciation = pronunciation_identity(rules) if rules else None
        complete = []
        excerpts = []
        for recipe_path in cache.glob('*/recipe.json'):
            try:
                within(cache,recipe_path)
            except (OSError,ValueError):
                continue
            recipe = read_optional(recipe_path)
            profile = recipe_path.parent.name
            if (recipe.get('voice_sha256') != voice or recipe.get('palette_sha256') != plan['palette_sha256']
                    or recipe.get('parameters') != span['parameters'] or recipe.get('pronunciation') != pronunciation
                    or recipe.get('splitter') != 'linguistic-v1' or digest(recipe) != profile):
                continue
            chunks = split_linguistic(span['text'],recipe['max_chars'])
            blocks = [self._preview_block(recipe_path.parent,text,excerpts) for text in chunks]
            if all(blocks):
                paths = tuple(path for block in blocks for path in block)
                complete.append(PortionPreview(paths,span['text'],pause_ms=recipe['pause_ms']))
        return max(complete or excerpts,key=lambda preview:max(path.stat().st_mtime_ns for path in preview.paths),
                   default=None)

    def _preview_block(self, profile, text, excerpts, depth=0):
        key = digest(dict(profile=profile.name,text=text))
        try:
            accepted = within(profile,profile/'chunks'/(key+'.wav'))
            receipt = read_optional(receipt_path(accepted))
            if (receipt.get('text')==text and (receipt.get('verification') or {}).get('passed') is True
                    and receipt_matches(accepted,key)):
                return (accepted,)
        except (OSError,ValueError):
            pass

        rejected = []
        for report_path in (profile/'rejected'/key).glob('attempt_*.json'):
            report = read_optional(report_path)
            if report.get('text') != text or not report.get('sha256'):
                continue
            try:
                path = within(profile,report_path.with_suffix('.wav'))
                rejected.append((path.stat().st_mtime_ns,path,report['sha256']))
            except (OSError,ValueError):
                continue
        for _,path,checksum in sorted(rejected,reverse=True):
            try:
                if file_hash(path)==checksum:
                    read_wave(path)
                    excerpts.append(PortionPreview((path,),text,complete=False))
                    return (path,)
            except (OSError,ValueError,EOFError,wave.Error):
                continue

        # Le générateur tente jusqu'à deux niveaux de découpage de secours.
        if depth < 2:
            normal = tuple(recovery_parts(text))
            early = tuple(early_recovery_parts(text) or normal)
            for pieces in dict.fromkeys((early,normal)):
                if len(pieces)>1:
                    blocks = [self._preview_block(profile,piece,excerpts,depth+1) for piece in pieces]
                    if all(blocks):
                        return tuple(path for block in blocks for path in block)
        return ()

    def portion_preview_file(self, preview):
        if len(preview.paths)==1:
            return preview.paths[0]
        pcm = assemble([read_wave(path) for path in preview.paths],0,preview.pause_ms)
        key = sha256(pcm.frames).hexdigest()[:24]
        folder = self.root/'tmp/audio_playback'
        target = folder/f'portion-{pcm.sample_rate}-{key}.wav'
        with batch_lock(folder/'.admin-portion.lock'):
            try:
                if read_wave(target)==pcm:
                    return target
            except (OSError,ValueError,EOFError,wave.Error):
                pass
            atomic_wave(target,pcm)
        return target

    def preview_approved(self, book_id):
        book = Content(self.root).books[book_id]
        if not book.get('admin_preview_required'):
            return True
        proof = read_optional(self.root/'reports/admin/approvals'/(book_id+'.json'))
        try:
            return bool(proof.get('book')==digest(book) and proof.get('files') and
                        proof.get('voice')==file_hash(self.root/'chatterbox/Recording.wav') and
                        proof.get('palette')==file_hash(self.root/'audio/emotion_profiles.json') and
                        all(within(self.root,path).is_file() and file_hash(path)==sha for path,sha in proof['files'].items()))
        except (OSError,ValueError,AttributeError):
            return False


def codex_executable():
    found = shutil.which('codex') or shutil.which('codex.exe')
    if found:
        return found
    base = Path(os.environ.get('LOCALAPPDATA',''))/'OpenAI/Codex/bin'
    choices = list(base.glob('*/codex.exe')) if base.is_dir() else []
    return str(max(choices,key=lambda p:p.stat().st_mtime)) if choices else None


def hidden_process_options():
    return dict(creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == 'nt' else dict(start_new_session=True)


class AdminJobs:
    """Un seul travail à la fois ; aucune attente ni inférence sur le thread Tk."""
    def __init__(self, root=ROOT, popen=None, worker_threads=None):
        self.root = Path(root).resolve()
        self.folder = self.root/'reports/admin'
        self.popen = popen or subprocess.Popen
        self.worker_threads = worker_threads
        self.lock = threading.RLock()
        self.process = None
        self.thread = None
        self.cancelled = threading.Event()
        self.current = read_optional(self.folder/'last_job.json')

    @property
    def remote_config_path(self):
        return self.root/'sessions/audio_worker.json'

    @property
    def worker_label(self):
        if not self.remote_config_path.is_file():
            return 'ce portable'
        try:
            from engine.remote_audio import load_config
            config = load_config(self.remote_config_path)
            return f"PC fixe {config['target']}"
        except (OSError,ValueError,KeyError):
            return 'worker SSH à configurer'

    @property
    def busy(self):
        return bool(self.thread and self.thread.is_alive())

    @property
    def remote_active(self):
        with self.lock:
            commands = self.current.get('commands',[])
            index = self.current.get('command_index',0)
            return bool(0 <= index < len(commands) and commands[index].get('remote'))

    @property
    def background_active(self):
        if self.busy or self.current.get('status') != 'running' or not self.remote_active:
            return False
        try:
            with batch_lock(self.folder/'.jobs.lock'):
                return False
        except RuntimeError:
            return True

    def snapshot(self):
        with self.lock:
            if not self.busy and self.current.get('status') == 'running':
                latest = read_optional(self.folder/'last_job.json')
                current_folder = self.current.get('folder')
                if current_folder and latest.get('folder') == current_folder and latest.get('status') != 'running':
                    self.current = latest
            value = copy.deepcopy(self.current)
        if not self.busy and value.get('status') == 'running':
            value['status'] = 'background' if self.background_active else 'interrupted'
        if value.get('status')=='succeeded' and value.get('intent',{}).get('kind')=='audio':
            errors = self.report_errors(value)
            if errors:
                value.update(status='failed',error='\n'.join(errors))
        return value

    def report_errors(self, job):
        errors = []
        for spec in job.get('commands',[]):
            if not spec.get('report'):
                continue
            report = read_optional(within(self.root,spec['report']))
            if report.get('status')!='ready':
                details = [s.get('error','Segment non validé.') for s in report.get('segments',[]) if s.get('status')=='failed']
                errors.extend(details or [report.get('error') or 'Le générateur n’a pas terminé la validation de ses audios.'])
        return errors

    def audio_record(self, book_id, automatic, segment_id):
        job = self.snapshot()
        intent = job.get('intent',{})
        if (intent.get('kind')=='audio' and intent.get('book_id')==book_id and
                intent.get('segment_id') in (None,segment_id)):
            for spec in job.get('commands',[]):
                if ('--automatic' in spec.get('command',[])) != automatic or not spec.get('report'):
                    continue
                report = read_optional(within(self.root,spec['report']))
                record = next((r for r in report.get('segments',[]) if r.get('segment_id')==segment_id),{})
                if record or self.busy:
                    return record,intent
        report_dir = self.root/'reports'/book_id
        if automatic:
            report_dir /= 'automatic'
        report = read_optional(report_dir/'generation_status.json')
        return next((r for r in report.get('segments',[]) if r.get('segment_id')==segment_id),{}),{}

    def _save(self):
        atomic_json(self.folder/'last_job.json',self.current)
        atomic_json(Path(self.current['folder'])/'job.json',self.current)

    def start_audio(self, book_id, automatic=False, segment_id=None, regenerate=False, both=False, first=False,
                    regeneration_id=None, spans=None, restore_take=None, emotion=None,
                    shutdown_when_idle=False, skip_ready=False):
        inventory = AudioInventory(self.root)
        if regenerate and not segment_id:
            raise ValueError('Sélectionner un audio pour demander une nouvelle prise.')
        modes = [False,True] if both or first else [automatic]
        rows = {mode:inventory.rows(book_id,mode) for mode in modes}
        if segment_id and not any(r['plan']['segment_id']==segment_id for r in rows[automatic]):
            raise ValueError('La sélection n’appartient pas au conte courant.')
        selected = next((r for r in rows[automatic] if r['plan']['segment_id']==segment_id),None)
        if spans is not None:
            if (not regenerate or not selected or selected['status']!='ready' or not spans or both or first or
                    any(type(n) is not int or not 1 <= n <= len(selected['plan']['spans']) for n in spans)):
                raise ValueError('Sélectionner des portions d’un segment prêt pour cette nouvelle prise.')
            spans = sorted(set(spans))
        palette = Content.read(self.root/'audio/emotion_profiles.json')['profiles']
        if emotion is not None and (spans is None or emotion not in ('default',*palette)):
            raise ValueError('Choisir des portions et un ton présent dans la palette.')
        if restore_take and (regenerate or not selected or both or first or
                             not any(v['key']==restore_take and not v['current'] for v in inventory.takes(selected['plan']))):
            raise ValueError('Sélectionner une ancienne prise validée de ce segment.')
        if shutdown_when_idle and not self.remote_config_path.is_file():
            raise ValueError('L’extinction automatique nécessite un worker SSH configuré.')
        remaining = None
        if skip_ready and not regenerate and not restore_take:
            remaining = {}
            for mode in modes:
                selection = [selected] if segment_id else rows[mode][:1] if first else rows[mode]
                remaining[mode] = [row['plan']['segment_id'] for row in selection if row['status']!='ready']
            if not any(remaining.values()):
                return None
        if not first and not inventory.preview_approved(book_id):
            first_ids = {values[0]['plan']['segment_id'] for values in rows.values()}
            if not segment_id or segment_id not in first_ids:
                raise ValueError('Écouter puis valider les premiers audios des deux modes avant de compléter ce conte.')
        token = regeneration_id or uuid.uuid4().hex
        intent = dict(kind='audio',book_id=book_id,automatic=automatic,segment_id=segment_id,
                      regenerate=regenerate,both=both,first=first,regeneration_id=token,spans=spans,
                      restore_take=restore_take,emotion=emotion,shutdown_when_idle=bool(shutdown_when_idle))
        if skip_ready:
            intent['skip_ready'] = True
        def specifications(folder):
            specs = []
            remote_config = None
            if self.worker_threads is None and self.remote_config_path.is_file():
                from engine.remote_audio import load_config
                remote_config = load_config(self.remote_config_path)
            for mode in modes:
                if remaining is not None and not remaining[mode]:
                    continue
                runtime = self.root/'.venv-tts/Scripts/python.exe'
                if self.worker_threads is None:
                    command = [str(runtime) if runtime.is_file() else sys.executable,
                               str(self.root/'generer_audio_conte.py'),'--book',book_id]
                else:
                    command = [sys.executable,'-m','tools.generate_story_audio','--book',book_id,
                               '--threads',str(self.worker_threads)]
                if mode:
                    command.append('--automatic')
                if segment_id:
                    command += ['--segment-id',segment_id]
                elif first:
                    command += ['--segment','1']
                elif remaining is not None:
                    for identifier in remaining[mode]:
                        command += ['--include-segment-id',identifier]
                if regenerate:
                    command += ['--regenerate','--regeneration-id',token]
                for number in spans or []:
                    command += ['--span',str(number)]
                if emotion is not None:
                    command += ['--emotion',emotion]
                if restore_take:
                    command += ['--restore-take',restore_take]
                report = folder/('automatic' if mode else 'interactive')/'generation_status.json'
                progress_total = len(remaining[mode]) if remaining is not None else (1 if segment_id or first else len(rows[mode]))
                progress_mode = 'Écoute automatique' if mode else 'Jeu interactif'
                # Une action ciblée ne remplace pas le rapport du lot complet.
                if segment_id or first or remaining is not None:
                    command += ['--report',str(report)]
                else:
                    report = self.root/'reports'/book_id/('automatic/generation_status.json' if mode else 'generation_status.json')
                if remote_config:
                    request_id = uuid.uuid4().hex
                    remote_command = [sys.executable,'-m','engine.remote_audio','--root',str(self.root),
                                      '--config',str(self.remote_config_path),'--request-id',request_id,
                                      '--book',book_id,'--',*command[2:]]
                    specs.append(dict(command=remote_command,report=str(report),progress_total=progress_total,
                                      progress_mode=progress_mode,
                                      remote=dict(request_id=request_id,config=str(self.remote_config_path),
                                                  target=remote_config['target'])))
                else:
                    specs.append(dict(command=command,report=str(report),progress_total=progress_total,
                                      progress_mode=progress_mode))
            return specs
        label = 'Génération audio'
        if regenerate:
            label = 'Nouvelle prise partielle' if spans else 'Nouvelle prise'
        if restore_take:
            label = 'Restauration d’une prise'
        return self.start(label,intent,specifications)

    def start(self, label, intent, specifications, finish=None):
        if self.busy:
            raise ValueError('Une tâche est déjà en cours.')
        guard = batch_lock(self.folder/'.jobs.lock')
        guard.__enter__()
        try:
            folder = self.folder/'jobs'/uuid.uuid4().hex
            folder.mkdir(parents=True,exist_ok=True)
            specs = specifications(folder)
        except Exception:
            guard.__exit__(*sys.exc_info())
            raise
        self.cancelled.clear()
        self.current = dict(label=label,intent=intent,folder=str(folder),status='running',started=time.time(),
                            commands=specs,command_index=0,log=str(folder/'journal.log'),error='')
        try:
            self._save()
            # Keep the process alive after the Tk window closes so a remote job
            # can finish, transfer its reports, and schedule its requested shutdown.
            self.thread = threading.Thread(target=self._run,args=(guard,finish),daemon=False,name='story-admin-job')
            self.thread.start()
        except Exception:
            guard.__exit__(*sys.exc_info())
            raise
        return self.current

    def _run(self, guard, finish):
        failed = []
        try:
            environment = dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONUNBUFFERED='1')
            with Path(self.current['log']).open('ab') as log:
                for index,spec in enumerate(self.current['commands']):
                    if self.cancelled.is_set():
                        break
                    with self.lock:
                        self.current['command_index'] = index
                        self._save()
                    log.write(f"\n--- audio {index+1}/{len(self.current['commands'])} ---\n".encode('utf-8'))
                    log.flush()
                    source = open(spec['stdin'],'rb') if spec.get('stdin') else subprocess.DEVNULL
                    try:
                        with self.lock:
                            if self.cancelled.is_set():
                                break
                            self.process = self.popen(spec['command'],cwd=self.root,stdin=source,stdout=log,
                                                      stderr=subprocess.STDOUT,env=environment,**hidden_process_options())
                        code = self.process.wait()
                    finally:
                        if hasattr(source,'close'):
                            source.close()
                    if code:
                        details = self.report_errors(dict(commands=[spec])) if spec.get('report') else []
                        failed.extend(details or [f'Tâche {index+1} terminée avec le code {code}. Voir le journal.'])
                if self.cancelled.is_set():
                    status = 'stopped'
                elif failed:
                    status = 'failed'
                else:
                    if self.current.get('intent',{}).get('kind')=='audio':
                        errors = self.report_errors(self.current)
                        if errors:
                            raise ValueError('\n'.join(errors))
                    if finish:
                        finish()
                    status = 'succeeded'
            with self.lock:
                self.current.update(status=status,error='\n'.join(failed),finished=time.time())
                self._save()
        except Exception as exc:
            with self.lock:
                self.current.update(status='stopped' if self.cancelled.is_set() else 'failed',error=str(exc),finished=time.time())
                self._save()
        finally:
            self.process = None
            intent = self.current.get('intent',{})
            if intent.get('kind') == 'audio' and intent.get('shutdown_when_idle',intent.get('shutdown_after_success',False)):
                try:
                    remote = next((spec.get('remote') for spec in self.current.get('commands',[])
                                   if spec.get('remote')),None)
                    if not remote:
                        raise ValueError('L’extinction automatique est indisponible pour cette tâche locale.')
                    with Path(self.current['log']).open('a',encoding='utf-8') as log:
                        log.write('\nTâche terminée ; programmation de l’extinction du PC fixe…\n')
                    from engine.remote_audio import schedule_shutdown
                    schedule_shutdown(remote['config'])
                except Exception as exc:
                    with self.lock:
                        self.current['shutdown_error'] = str(exc)
                        self._save()
                    try:
                        with Path(self.current['log']).open('a',encoding='utf-8') as log:
                            log.write(f'Impossible de programmer l’extinction : {exc}\n')
                    except OSError:
                        pass
            guard.__exit__(None,None,None)

    def stop(self):
        self.cancelled.set()
        with self.lock:
            process = self.process
            index = self.current.get('command_index',0)
            commands = self.current.get('commands',[])
            remote = commands[index].get('remote') if 0 <= index < len(commands) else None
            if remote:
                def cancel_remote_job():
                    try:
                        from engine.remote_audio import cancel_remote
                        cancel_remote(remote['config'],remote['request_id'])
                    except Exception as exc:
                        try:
                            with Path(self.current['log']).open('a',encoding='utf-8') as log:
                                log.write(f'\nArrêt SSH distant : {exc}\n')
                        except OSError:
                            pass
                threading.Thread(target=cancel_remote_job,daemon=True,name='cancel-remote-audio').start()
            if process is not None and process.poll() is None:
                if os.name == 'nt':
                    # Le Python du venv est un redirecteur : arrêter aussi son enfant.
                    result = subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL,check=False,creationflags=subprocess.CREATE_NO_WINDOW)
                    if result.returncode:
                        # Certaines sessions Windows refusent taskkill malgré la propriété
                        # du processus ; TerminateProcess reste disponible pour le parent.
                        try:
                            process.terminate()
                        except OSError:
                            pass
                else:
                    try:
                        os.killpg(process.pid,signal.SIGTERM)
                    except ProcessLookupError:
                        pass

    def resume(self, shutdown_when_idle=None, skip_ready=None):
        intent = self.snapshot().get('intent',{})
        if intent.get('kind') == 'audio':
            options = {key:value for key,value in intent.items()
                       if key not in ('kind','shutdown_after_success','shutdown_when_idle')}
            saved_shutdown = intent.get('shutdown_when_idle',intent.get('shutdown_after_success',False))
            options['shutdown_when_idle'] = bool(saved_shutdown if shutdown_when_idle is None else shutdown_when_idle)
            if skip_ready is not None:
                options['skip_ready'] = skip_ready
            return self.start_audio(**options)
        if intent.get('kind') == 'import':
            from engine.story_import import StoryImports
            return StoryImports(self.root).prepare(self,intent['draft'])
        raise ValueError('Aucune tâche à reprendre.')

    def log_tail(self, limit=16000):
        path = self.snapshot().get('log')
        if not path:
            return ''
        try:
            raw = read_task_log_tail(within(self.root,path),limit)
            lines = []
            for line in raw.splitlines():
                try:
                    event = json.loads(line)
                    item = event.get('item',{})
                    line = item.get('text') or event.get('message') or ''
                except (ValueError,AttributeError):
                    pass
                if line and not line.startswith('Sampling:'):
                    lines.append(line)
            return '\n'.join(lines[-100:])
        except OSError:
            return ''

    def progress_log_tail(self, limit=1_000_000):
        """Tail brut destiné au statut, incluant les mises à jour Sampling de tqdm.

        Les lignes Sampling peuvent repousser l'en-tête du segment courant hors
        d'une petite fenêtre, ce qui ferait afficher 0 fichier traité pendant
        toute une portion.
        """
        path = self.snapshot().get('log')
        if not path:
            return ''
        try:
            return read_task_log_tail(within(self.root,path),limit)
        except OSError:
            return ''
