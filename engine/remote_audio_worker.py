"""Worker Linux appelé par le panneau via SSH ; aucune dépendance graphique."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import tarfile
import time


def export_ready_audio(root, book, report_path, segment_id, stream):
    from audio.tts_batch import file_hash, receipt_matches, receipt_path

    root = Path(root).resolve()
    report = (root/report_path).resolve()
    if not report.is_relative_to(root/'reports'):
        raise ValueError('Rapport audio hors du dossier des rapports.')
    state = json.loads(report.read_text(encoding='utf-8'))
    record = next((r for r in state['segments'] if r['segment_id']==segment_id and r['status']=='ready'),None)
    if not record:
        raise ValueError('Ce segment distant n’est pas encore prêt.')
    target = Path(record['output_file']).resolve()
    if not target.is_relative_to(root) or target.name != segment_id+'.wav':
        raise ValueError('Chemin du WAV distant inattendu.')
    proof_path = receipt_path(target)
    proof = json.loads(proof_path.read_text(encoding='utf-8'))
    check = proof['verification']
    if (proof['segment_id']!=segment_id or proof['sha256']!=record['sha256'] or check.get('passed') is not True
            or check.get('final_review_required') is not True or check.get('review_verifier')!='Whisper Medium'
            or not receipt_matches(target,proof['identity'])):
        raise ValueError('WAV distant incompatible avec son reçu de validation.')
    files = [target,proof_path]
    cache = (root/'audio/experiments'/book/'cache').resolve()
    for part in proof['components']:
        component = Path(part['file']).resolve()
        if not component.is_relative_to(cache) or file_hash(component)!=part['sha256']:
            raise ValueError('Composant distant absent ou incompatible.')
        files.extend((component,receipt_path(component),component.parent.parent/'recipe.json'))
    with tarfile.open(fileobj=stream,mode='w|gz') as archive:
        for path in dict.fromkeys(files):
            archive.add(path,arcname=path.relative_to(root).as_posix(),recursive=False)


def safe_extract(archive_path, root):
    root = Path(root).resolve()
    with tarfile.open(archive_path, 'r:gz') as archive:
        for item in archive.getmembers():
            if not item.isfile():
                raise ValueError('Archive source inattendue.')
            target = (root/item.name).resolve()
            if not target.is_relative_to(root):
                raise ValueError('Archive source hors du projet.')
        archive.extractall(root, filter='data')


def cancel(root, request_id):
    pid_file = Path(root)/'.remote_admin/jobs'/f'{request_id}.json'
    try:
        state = json.loads(pid_file.read_text(encoding='utf-8'))
        os.killpg(int(state['pgid']), signal.SIGTERM)
        print('Arrêt demandé au processus audio distant.', flush=True)
        return 0
    except FileNotFoundError:
        print('Aucun processus distant actif pour cette demande.', flush=True)
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f'Arrêt distant impossible : {exc}', file=sys.stderr, flush=True)
        return 1


def changed_files(root, book, since_ns, request_id, report_path=None):
    root = Path(root)
    candidates = [root/'audio/experiments'/book, root/'reports'/book,
                  root/'reports/admin/jobs'/request_id]
    if report_path:
        report = (root/PurePosixPath(report_path)).resolve()
        if report.is_relative_to(root.resolve()):
            candidates.append(report.parent)
    result = []
    for folder in candidates:
        if folder.is_dir():
            for path in folder.rglob('*'):
                try:
                    if path.is_file() and path.stat().st_mtime_ns >= since_ns-2_000_000_000:
                        result.append(path)
                except OSError:
                    continue
    return sorted(set(result))


def sync_marker(root, book):
    folder=Path(root)/'.remote_admin/sync'
    folder.mkdir(parents=True,exist_ok=True)
    return folder/f'{book}.json'


def acknowledge(root, book, request_id):
    from audio.tts_batch import atomic_json, batch_lock

    if not book or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in book):
        raise ValueError('Identifiant de conte distant invalide.')
    if not re.fullmatch(r'[0-9a-fA-F-]+',request_id):
        raise ValueError('Identifiant distant invalide.')
    result = Path(root)/'.remote_admin/results'/f'{request_id}.json'
    exported = json.loads(result.read_text(encoding='utf-8'))
    if exported['book'] != book:
        raise ValueError('Le résultat distant appartient à un autre conte.')
    marker=sync_marker(root,book)
    with batch_lock(marker.with_suffix('.lock')):
        previous = json.loads(marker.read_text(encoding='utf-8')) if marker.is_file() else {}
        atomic_json(marker,{'last_synced_ns':max(previous.get('last_synced_ns',0),exported['through_ns'])})
    return 0


def shutdown_pending(root):
    try:
        until = float((Path(root)/'.remote_admin/shutdown-until').read_text())
        return 0 < until-time.monotonic() <= 75
    except (OSError,ValueError):
        return False


@contextmanager
def worker_operation(root):
    from audio.tts_batch import batch_lock

    with batch_lock(Path(root)/'.remote_admin/.operation.lock'):
        if shutdown_pending(root):
            raise ValueError('L’extinction du PC fixe est programmée.')
        yield


def schedule_poweroff(root):
    with worker_operation(root):
        marker = Path(root)/'.remote_admin/shutdown-until'
        marker.write_text(str(time.monotonic()+75))
        try:
            subprocess.run(['sudo','-n','/usr/sbin/shutdown','-h','+1'],check=True,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,timeout=10)
        except (OSError,subprocess.SubprocessError) as exc:
            marker.unlink(missing_ok=True)
            detail = getattr(exc,'stderr','') or str(exc)
            raise ValueError('Impossible de programmer l’extinction : '+detail.strip()) from exc


def run(root, request_id, book, source_archive, report_path, generator_args):
    from audio.tts_batch import atomic_json

    root = Path(root).resolve()
    if not request_id or any(c not in '0123456789abcdef-' for c in request_id.lower()):
        raise ValueError('Identifiant distant invalide.')
    if not book or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in book):
        raise ValueError('Identifiant de conte distant invalide.')
    archive_path = Path(source_archive)
    if not archive_path.is_absolute():
        archive_path = root/archive_path
    safe_extract(archive_path, root)
    archive_path.unlink(missing_ok=True)
    generator_args = list(generator_args)
    if generator_args and generator_args[0] == '--':
        generator_args = generator_args[1:]
    if not generator_args or generator_args[0] != '--book' or book not in generator_args:
        raise ValueError('Commande audio distante inattendue.')
    python = Path(sys.executable)
    # Le worker est lancé avec l’interpréteur configuré par le portable.
    marker=sync_marker(root,book)
    if marker.is_file():
        try:
            since_ns=int(json.loads(marker.read_text(encoding='utf-8'))['last_synced_ns'])
        except (OSError,ValueError,KeyError,TypeError,json.JSONDecodeError):
            since_ns=0
    else:
        # La copie initiale du worker provient du portable ; seuls ses résultats
        # postérieurs à cette mise en place doivent être rapatriés.
        since_ns=time.time_ns()
        marker.write_text(json.dumps({'last_synced_ns':since_ns}),encoding='utf-8')
    state_dir = root/'.remote_admin/jobs'
    state_dir.mkdir(parents=True, exist_ok=True)
    pid_file = state_dir/f'{request_id}.json'
    output_dir = root/'.remote_admin/results'
    output_dir.mkdir(parents=True, exist_ok=True)
    result_archive = output_dir/f'{request_id}.tar.gz'
    proc = None
    code = 1
    try:
        proc = subprocess.Popen([str(python), '-m', 'tools.generate_story_audio', *generator_args],
                                cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                bufsize=1, start_new_session=True)
        pid_file.write_text(json.dumps({'pid':proc.pid,'pgid':proc.pid}), encoding='utf-8')
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
        code = proc.wait()
    except (KeyboardInterrupt, BrokenPipeError):
        if proc and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=20)
        code = 130
    finally:
        pid_file.unlink(missing_ok=True)
        through_ns = time.time_ns()
        files = changed_files(root, book, since_ns, request_id, report_path)
        with tarfile.open(result_archive, 'w:gz') as archive:
            for path in files:
                archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
        atomic_json(result_archive.with_name(f'{request_id}.json'),{'book':book,'through_ns':through_ns})
        print(f'\nRésultats préparés : {len(files)} fichiers à rapatrier.', flush=True)
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    if not argv or argv[0] not in ('run','cancel','ack','export','shutdown'):
        parser.error('indiquer run, cancel, ack, export ou shutdown')
    action=argv.pop(0)
    if action == 'run':
        if '--' in argv:
            separator=argv.index('--')
            options,generator_args=argv[:separator],argv[separator+1:]
        else:
            options,generator_args=argv,[]
    else:
        options,generator_args=argv,[]
    parser.add_argument('--root', required=True)
    parser.add_argument('--request-id', required=action!='shutdown')
    parser.add_argument('--book', default='')
    parser.add_argument('--source-archive', default='')
    parser.add_argument('--report-path', default='')
    parser.add_argument('--segment-id', default='')
    args = parser.parse_args(options)
    try:
        if action == 'shutdown':
            schedule_poweroff(args.root)
            return 0
        if action == 'cancel':
            return cancel(args.root, args.request_id)
        if action == 'ack':
            if not args.book:
                raise ValueError('Le nom du conte est requis pour accuser réception.')
            return acknowledge(args.root,args.book,args.request_id)
        if action == 'export':
            if not all(re.fullmatch(r'[a-zA-Z0-9_-]+',v) for v in (args.book,args.segment_id)):
                raise ValueError('Conte ou segment distant invalide.')
            export_ready_audio(args.root,args.book,args.report_path,args.segment_id,sys.stdout.buffer)
            return 0
        with worker_operation(args.root):
            return run(args.root,args.request_id,args.book,args.source_archive,args.report_path,generator_args)
    except Exception as exc:
        print(f'Worker audio : {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
