"""Exécuter une demande audio du panneau sur un worker Linux par SSH."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

from engine.content import Content, ROOT
from audio.tts_batch import atomic_json, digest, file_hash, receipt_matches, receipt_path
from audio.take_tones import effective_profile


def load_config(path):
    config = Content.read(path)
    if not isinstance(config,dict):
        raise ValueError('sessions/audio_worker.json doit contenir un objet JSON.')
    target = str(config.get('target', '')).strip()
    remote_root = str(config.get('root', '')).strip()
    python = str(config.get('python', '')).strip()
    if not target or target.startswith('-') or any(c.isspace() for c in target):
        raise ValueError('Configurer target dans sessions/audio_worker.json (ex. edouard@debianPC).')
    if not remote_root.startswith('/') or any(c.isspace() for c in remote_root):
        raise ValueError('root doit être un chemin absolu Linux du PC fixe.')
    if not python.startswith('/') or any(c.isspace() for c in python):
        raise ValueError('python doit être le chemin absolu de .venv-tts/bin/python sur Debian.')
    threads = config.get('threads', 4)
    if type(threads) is not int or not 1 <= threads <= 32:
        raise ValueError('threads doit être un entier entre 1 et 32.')
    return dict(target=target, root=remote_root.rstrip('/'), python=python, threads=threads)


def source_files(root):
    """Fichiers éditoriaux et code à synchroniser, sans modèles ni caches."""
    root = Path(root).resolve()
    files = set()
    for folder in ('audio', 'engine', 'tools'):
        for path in (root/folder).rglob('*.py'):
            relative = path.relative_to(root)
            if (path.is_file() and not (relative.parts[0] == 'audio' and len(relative.parts) > 1
                                        and relative.parts[1] in ('runtime','experiments'))):
                files.add(path)
    files.update(p for p in (root/'content').rglob('*') if p.is_file())
    files.update(root/p for p in ('config.json', 'audio/emotion_profiles.json',
                                  'audio/generation_settings.json', 'chatterbox/Recording.wav')
                 if (root/p).is_file())
    return sorted(files)


def create_source_archive(root, destination):
    root = Path(root).resolve()
    with tarfile.open(destination, 'w:gz') as archive:
        for path in source_files(root):
            name = path.relative_to(root).as_posix()
            if name == 'audio/generation_settings.json':
                settings = Content.read(path)
                review = settings.get('asr_review_model')
                if isinstance(review, str):
                    settings['asr_review_model'] = review.replace('\\', '/')
                data = json.dumps(settings, ensure_ascii=False, indent=2).encode('utf-8')+b'\n'
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = path.stat().st_mode & 0o777
                import io
                archive.addfile(info, io.BytesIO(data))
            else:
                archive.add(path, arcname=name, recursive=False)


def safe_extract(archive_path, root, *, keep=()):
    root = Path(root).resolve()
    extracted = []
    with tarfile.open(archive_path, 'r:gz') as archive:
        members = []
        for item in archive.getmembers():
            if not item.isfile():
                raise ValueError('Archive distante inattendue : seuls les fichiers ordinaires sont acceptés.')
            target = (root/item.name).resolve()
            if not target.is_relative_to(root):
                raise ValueError('L’archive distante contient un chemin hors du projet.')
            if target not in keep or not target.is_file():
                members.append(item)
                extracted.append(target)
        archive.extractall(root, members, filter='data')
    return extracted


def localize_remote_paths(value, root, remote_root):
    """Rebase absolute paths inside worker JSON onto the local project copy."""
    root = Path(root).resolve()
    prefix = remote_root.rstrip('/')
    if isinstance(value,str):
        if value == prefix:
            return str(root)
        if value.startswith(prefix+'/'):
            relative = PurePosixPath(value).relative_to(PurePosixPath(prefix))
            return str(root.joinpath(*relative.parts))
        return value
    if isinstance(value,list):
        return [localize_remote_paths(item,root,prefix) for item in value]
    if isinstance(value,dict):
        return {localize_remote_paths(key,root,prefix):localize_remote_paths(item,root,prefix)
                for key,item in value.items()}
    return value


def localize_result_paths(paths, root, remote_root):
    """Translate worker-root references in returned JSON/JSONL metadata."""
    for path in paths:
        if path.suffix.lower() not in ('.json','.jsonl'):
            continue
        try:
            original = path.read_text(encoding='utf-8')
            if path.suffix.lower()=='.jsonl':
                lines = original.splitlines(keepends=True)
                rewritten = ''.join(json.dumps(localize_remote_paths(json.loads(line),root,remote_root),
                                                ensure_ascii=False)+('\n' if line.endswith(('\n','\r')) else '')
                                    for line in lines if line.strip())
            else:
                rewritten = json.dumps(localize_remote_paths(json.loads(original),root,remote_root),
                                        ensure_ascii=False,indent=2)+'\n'
        except (OSError,UnicodeError,json.JSONDecodeError):
            continue
        if rewritten != original:
            temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.partial')
            try:
                temporary.write_text(rewritten,encoding='utf-8',newline='\n')
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)


def local_audio_plans(root, generator_args):
    from engine.audio_admin import within
    from tools.generate_story_audio import parser, plans_for_book

    try:
        args = parser().parse_args(generator_args)
        content = Content(root)
        configured = content.config.get('book_audio_roots',{}).get(args.book)
        if not configured:
            return {}
        args.output_dir = within(root,root/configured)
        return {plan['segment_id']:plan for plan in plans_for_book(args,content)}
    except (OSError,ValueError,KeyError,TypeError,SystemExit):
        return {}


def localize_receipt(receipt, plan, root, files_root):
    recipes = []
    for component in receipt['components']:
        relative = Path(component['file']).resolve().relative_to(root)
        component_path = files_root/relative
        if file_hash(component_path) != component['sha256']:
            raise ValueError('Prise rapatriée absente ou empreinte incorrecte.')
        recipe = Content.read(component_path.parent.parent/'recipe.json')
        if recipe.get('palette_sha256') != plan['palette_sha256']:
            raise ValueError('La palette de la prise distante ne correspond pas au plan local.')
        recipes.append(recipe)
    if not recipes:
        raise ValueError('Reçu sans portions audio.')
    recipe = recipes[0]
    if any(r['model'] != recipe['model'] or r['environment'] != recipe['environment']
           or r['torch_threads'] != recipe['torch_threads'] for r in recipes[1:]):
        raise ValueError('Les portions rapatriées n’utilisent pas la même recette.')
    profile = digest(dict(plan=plan,voice=receipt['voice_sha256'],model=recipe['model'],
                          environment=recipe['environment'],threads=recipe['torch_threads'],
                          pipeline='faithful-styled-v1'))
    receipt['profile'] = profile
    receipt['effective_profile'] = effective_profile(profile,receipt.get('tone_overrides',{}))
    receipt['identity'] = digest(dict(profile=profile,text=plan['text'],segment_id=plan['segment_id']))


def matches_plan(receipt, plan):
    check = receipt.get('verification',{})
    return (plan and receipt.get('segment_id')==plan['segment_id'] and receipt.get('text')==plan['text']
            and check.get('passed') is True and check.get('final_review_required') is True
            and check.get('review_verifier')=='Whisper Medium')


def localize_receipt_identities(paths, root, generator_args):
    """Recompute output identities with local plan paths after an SSH run."""
    root = Path(root).resolve()
    args = list(generator_args)
    if '--book' in args[:-1]:
        book = args[args.index('--book')+1]
        plans = local_audio_plans(root,['--book',book])
        plans.update(local_audio_plans(root,['--book',book,'--automatic']))
    else:
        plans = local_audio_plans(root,args)
    for path in paths:
        if path.suffix.lower() != '.json' or not path.name.lower().endswith('.wav.json'):
            continue
        try:
            receipt = json.loads(path.read_text(encoding='utf-8'))
            plan = plans.get(receipt.get('segment_id'))
            if not matches_plan(receipt,plan):
                continue
            target = Path(plan['output_file'])
            if not receipt_matches(target,receipt.get('identity','')):
                continue
            localize_receipt(receipt,plan,root,root)
            atomic_json(path,receipt)
        except (OSError,ValueError,KeyError,TypeError):
            continue


def install_ready_audio(archive, root, remote_root, plan, staging):
    extracted = set(safe_extract(archive,staging))
    target = Path(plan['output_file']).resolve()
    staged_wave = staging/target.relative_to(root)
    staged_receipt = receipt_path(staged_wave)
    receipt = localize_remote_paths(Content.read(staged_receipt),root,remote_root)
    if (not matches_plan(receipt,plan) or receipt['voice_sha256']!=file_hash(root/'chatterbox/Recording.wav')
            or not receipt_matches(staged_wave,receipt['identity']) or len(receipt['components'])!=len(plan['spans'])):
        raise ValueError('WAV rapatrié incompatible avec le plan ou le reçu.')
    cache = (root/'audio/experiments'/plan['book']/'cache').resolve()
    dependencies = set()
    for part in receipt['components']:
        component = Path(part['file']).resolve()
        if not component.is_relative_to(cache):
            raise ValueError('Composant rapatrié hors du cache du conte.')
        staged = staging/component.relative_to(root)
        proof = Content.read(receipt_path(staged))
        if not proof.get('verification',{}).get('passed') or not receipt_matches(staged,proof['identity']):
            raise ValueError('Reçu du composant rapatrié invalide.')
        dependencies.update((staged,receipt_path(staged),staged.parent.parent/'recipe.json'))
    if extracted != dependencies | {staged_wave,staged_receipt}:
        raise ValueError('Archive inattendue pour ce WAV.')
    localize_receipt(receipt,plan,root,staging)
    localize_result_paths((path for path in dependencies if path.name.endswith('.wav.json')),root,remote_root)
    atomic_json(staged_receipt,receipt)
    installed = set()
    for path in [*sorted(dependencies),staged_wave,staged_receipt]:
        local = (root/path.relative_to(staging)).resolve()
        if not local.is_relative_to(root):
            raise ValueError('Un fichier rapatrié sort du projet.')
        local.parent.mkdir(parents=True,exist_ok=True)
        if not local.is_file() or file_hash(local)!=file_hash(path):
            path.replace(local)
        installed.add(local)
    return installed


def receive_ready_audio(config, root, request_id, book, report_path, plan):
    segment_id = plan['segment_id']
    command = [config['python'],'-m','engine.remote_audio_worker','export','--root',config['root'],
               '--request-id',request_id,'--book',book,'--report-path',report_path,'--segment-id',segment_id]
    shell = f"cd {shlex.quote(config['root'])} && {shlex.join(command)}"
    try:
        with tempfile.TemporaryDirectory(dir=root/'tmp',prefix='audio-ssh-') as folder:
            folder = Path(folder)
            archive = folder/'segment.tar.gz'
            with archive.open('wb') as stream:
                subprocess.run(['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=10',config['target'],shell],
                               stdout=stream,check=True,timeout=120)
            installed = install_ready_audio(archive,root,config['root'],plan,folder/'files')
    except (OSError,ValueError,KeyError,TypeError,tarfile.TarError,subprocess.SubprocessError) as exc:
        print(f'Rapatriement différé pour {segment_id} : {exc}',file=sys.stderr,flush=True)
    else:
        print(f'Audio rapatrié : {segment_id}',flush=True)
        return installed
    return set()


def run_remote(root, config_path, request_id, book, generator_args):
    root = Path(root).resolve()
    config = load_config(config_path)
    if not shutil.which('ssh') or not shutil.which('scp'):
        raise ValueError('OpenSSH (ssh et scp) est requis sur le portable.')
    if not request_id or any(c not in '0123456789abcdef-' for c in request_id.lower()):
        raise ValueError('Identifiant de tâche distante invalide.')
    generator_args = list(generator_args)
    if generator_args and generator_args[0] == '--':
        generator_args = generator_args[1:]
    if '--threads' not in generator_args:
        generator_args += ['--threads', str(config['threads'])]
    report_path = None
    for index, value in enumerate(generator_args[:-1]):
        if value == '--report':
            local_path = Path(generator_args[index+1]).resolve()
            if not local_path.is_relative_to(root):
                raise ValueError('Le rapport sort du dossier du projet.')
            generator_args[index+1] = str(PurePosixPath(config['root']) /
                                           PurePosixPath(local_path.relative_to(root).as_posix()))
            report_path = generator_args[index+1]

    upload_relative = f'.remote_admin/uploads/{request_id}.tar.gz'
    result_relative = f'.remote_admin/results/{request_id}.tar.gz'
    local_archive = root/'tmp'/f'remote-source-{request_id}.tar.gz'
    local_result = root/'tmp'/f'remote-result-{request_id}.tar.gz'
    local_archive.parent.mkdir(parents=True, exist_ok=True)
    try:
        create_source_archive(root, local_archive)
        remote_upload = f"{config['root']}/{upload_relative}"
        mkdir = (f"mkdir -p {shlex.quote(config['root'])}/.remote_admin/uploads "
                 f"{shlex.quote(config['root'])}/.remote_admin/results "
                 f"{shlex.quote(config['root'])}/engine")
        checked_ssh(config, mkdir)
        subprocess.run(['scp', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                        str(local_archive), f"{config['target']}:{remote_upload}"],
                       check=True, timeout=120)
        # Bootstrap the runner before invoking it: the source archive can update
        # the remote project only after this module has started and extracted it.
        worker_module = root/'engine'/'remote_audio_worker.py'
        remote_worker = f"{config['target']}:{config['root']}/engine/remote_audio_worker.py"
        subprocess.run(['scp', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                        str(worker_module), remote_worker], check=True, timeout=30)
        remote_command = [config['python'], '-m', 'engine.remote_audio_worker', 'run',
                          '--root', config['root'], '--request-id', request_id,
                          '--book', book, '--source-archive', remote_upload]
        if report_path:
            remote_command += ['--report-path', report_path]
        remote_command += ['--']+generator_args
        shell = (f"cd {shlex.quote(config['root'])} && "+
                 f"{shlex.join(remote_command)}")
        plans = local_audio_plans(root,generator_args)
        live_report = report_path or f'{config["root"]}/reports/{book}/' + (
            'automatic/generation_status.json' if '--automatic' in generator_args else 'generation_status.json')
        queued = []
        with ThreadPoolExecutor(max_workers=1) as transfers, subprocess.Popen(
                ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=10',config['target'],shell],
                stdout=subprocess.PIPE,text=True,encoding='utf-8',errors='replace') as process:
            for line in process.stdout:
                print(line,end='',flush=True)
                match = re.fullmatch(r'Audio prêt : ([a-zA-Z0-9_-]+)',line.strip())
                if match and match[1] in plans:
                    queued.append(transfers.submit(receive_ready_audio,config,root,request_id,book,live_report,plans[match[1]]))
            code = process.wait()
        keep = set().union(*(transfer.result() for transfer in queued))
        remote_result = f"{config['target']}:{config['root']}/{result_relative}"
        try:
            subprocess.run(['scp', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                            remote_result, str(local_result)], check=True, timeout=120)
            extracted = safe_extract(local_result, root, keep=keep)
            localize_result_paths(extracted,root,config['root'])
            localize_receipt_identities(extracted,root,generator_args)
            try:
                acknowledge_remote(config,book,request_id)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f'Accusé de réception distant différé : {exc}', file=sys.stderr, flush=True)
        except subprocess.CalledProcessError:
            if code == 0:
                raise
            print('Le worker distant n’a pas pu rapatrier son rapport de fin.', file=sys.stderr, flush=True)
        finally:
            try:
                artifacts = [config['root']+'/'+result_relative,
                             f"{config['root']}/.remote_admin/results/{request_id}.json"]
                checked_ssh(config, f"rm -f -- {shlex.join(artifacts)}")
            except (OSError, subprocess.SubprocessError):
                pass
        return code
    finally:
        for path in (local_archive, local_result):
            try:
                path.unlink()
            except OSError:
                pass


def checked_ssh(config, remote_command, timeout=30):
    subprocess.run(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                    config['target'], remote_command], check=True, timeout=timeout,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


def schedule_shutdown(config_path):
    """Schedule shutdown only after remote results have been transferred."""
    config = load_config(config_path)
    worker = shlex.join([config['python'],'-m','engine.remote_audio_worker','shutdown','--root',config['root']])
    command = f"cd {shlex.quote(config['root'])} && {worker}"
    try:
        checked_ssh(config,command,timeout=15)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or '').strip()
        raise RuntimeError('Impossible de programmer l’extinction du PC fixe.'+
                           (f' {detail}' if detail else ' Vérifier les droits sudo du compte SSH.')) from exc


def acknowledge_remote(config, book, request_id):
    command = [config['python'], '-m', 'engine.remote_audio_worker', 'ack',
               '--root', config['root'], '--request-id', request_id,
               '--book', book]
    checked_ssh(config, f"cd {shlex.quote(config['root'])} && {shlex.join(command)}", timeout=12)


def cancel_remote(config_path, request_id):
    config = load_config(config_path)
    command = [config['python'], '-m', 'engine.remote_audio_worker', 'cancel',
               '--root', config['root'], '--request-id', request_id]
    checked_ssh(config, f"cd {shlex.quote(config['root'])} && {shlex.join(command)}", timeout=12)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--request-id', required=True)
    parser.add_argument('--book', required=True)
    parser.add_argument('generator_args', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        return run_remote(args.root, args.config, args.request_id, args.book, args.generator_args)
    except Exception as exc:
        print(f'Worker SSH : {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
