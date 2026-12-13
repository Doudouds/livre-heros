"""Commandes audio autorisées par une clé OpenSSH dédiée au téléphone."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import time

from audio.tts_batch import atomic_json
from engine.audio_admin import AdminJobs, AudioInventory, audio_job_progress
from engine.content import Content, ROOT
from engine.remote_audio_worker import schedule_poweroff, shutdown_pending, sync_marker, worker_operation


def decode_command(command):
    match = re.fullmatch(r'conte-admin-v1 ([A-Za-z0-9_-]{1,4096})',command)
    if not match:
        raise ValueError('Commande SSH d’administration non autorisée.')
    token = match[1]
    data = json.loads(base64.urlsafe_b64decode(token+'='*(-len(token)%4)))
    if not isinstance(data,dict):
        raise ValueError('Demande d’administration invalide.')
    return data


def worker_busy(root):
    try:
        with worker_operation(root):
            return False
    except (RuntimeError,ValueError):
        return True


def current_job(jobs, busy):
    if not jobs.current:
        return {}
    value = jobs.snapshot()
    status = value['status']
    if busy and status == 'interrupted' and jobs.current.get('status') == 'running':
        # A detached supervisor holds the same job lock as the desktop panel.
        from audio.tts_batch import batch_lock
        try:
            with batch_lock(jobs.folder/'.jobs.lock'):
                pass
        except RuntimeError:
            status = 'running'
    log = jobs.log_tail(5000)
    progress = audio_job_progress(dict(value,status=status),jobs.progress_log_tail())
    return dict(id=Path(value['folder']).name,status=status,book=value['intent'].get('book_id',''),
                error=value.get('error','')[:5000],log=log,progress=progress,
                can_resume=value['intent'].get('kind')=='audio' and status in ('interrupted','stopped','failed'))


def selected_row(rows, data):
    row = next((item for item in rows if item['plan']['segment_id'] == data.get('segment')),None)
    if not row:
        raise ValueError('Sélectionner un segment de ce conte et de ce mode.')
    return row


def job_request(data, jobs):
    action = data.get('action')
    if action == 'resume':
        job = current_job(jobs,False)
        if not job.get('can_resume') or job['id'] != data.get('job'):
            raise ValueError('La dernière tâche ne peut pas être reprise. Actualiser son état.')
        return jobs.current['intent']['book_id'],lambda: jobs.resume(shutdown_when_idle=False,skip_ready=True)
    book = data.get('book')
    mode = data.get('mode')
    if not isinstance(book,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',book) or mode not in ('interactive','automatic'):
        raise ValueError('Conte ou mode invalide.')
    options = dict(automatic=mode=='automatic')
    if action == 'generate':
        options['skip_ready'] = True
        target = data.get('target')
        if target == 'both':
            options['both'] = True
        elif target == 'first':
            options['first'] = True
        elif target != 'segment' or not isinstance(data.get('segment'),str) or not data['segment']:
            raise ValueError('Choisir les premiers audios, les deux modes ou un segment.')
        else:
            options['segment_id'] = data['segment']
    elif action == 'retake':
        segment = data.get('segment')
        spans = data.get('spans')
        emotion = data.get('emotion')
        if (not isinstance(segment,str) or not segment or
                (spans is not None and (not isinstance(spans,list) or not spans or
                                        any(type(number) is not int for number in spans))) or
                (emotion is not None and not isinstance(emotion,str))):
            raise ValueError('Sélection de reprise invalide.')
        options.update(segment_id=segment,regenerate=True,spans=spans,emotion=emotion)
    else:
        raise ValueError('Demande audio non autorisée.')
    return book,lambda: jobs.start_audio(book,**options)


def supervise(root, threads, data):
    with worker_operation(root):
        jobs = AdminJobs(root,worker_threads=threads)
        book, start = job_request(data,jobs)
        if book not in AudioInventory(root).books():
            raise ValueError('Conte audio inconnu.')
        marker = sync_marker(root,book)
        if not marker.is_file():
            atomic_json(marker,{'last_synced_ns':time.time_ns()})
        job = start()
        if job is None:
            print(json.dumps({'message':'Les audios demandés sont déjà prêts.'}),flush=True)
            return
        stop_file = Path(job['folder'])/'mobile-stop.json'
        try:
            print(json.dumps({'id':Path(job['folder']).name}),flush=True)
        except BrokenPipeError:
            pass
        finally:
            # Keep the generation detached from the SSH channel after acknowledging it.
            with open(os.devnull,'wb') as sink:
                os.dup2(sink.fileno(),sys.stdout.fileno())
        while jobs.busy:
            jobs.thread.join(.5)
            if jobs.busy and stop_file.exists() and not jobs.cancelled.is_set():
                jobs.stop()


def launch(root, threads, data):
    token = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
    process = subprocess.Popen([sys.executable,'-m','engine.mobile_audio_admin','--threads',str(threads),
                                '--supervise',token],cwd=root,start_new_session=True,stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8')
    with process.stdout as output:
        if not select.select([output],[],[],40)[0]:
            raise ValueError('Le PC n’a pas confirmé le lancement. Actualiser avant de relancer.')
        line = output.readline()
        if not line:
            raise ValueError('Le superviseur audio n’a pas démarré.')
        response = json.loads(line)
        if 'error' in response:
            process.wait()
            raise ValueError(response['error'])
        return response


def dispatch(root, threads, data):
    action = data.get('action')
    if action in ('generate','retake','resume'):
        return launch(root,threads,data)
    if action == 'shutdown':
        schedule_poweroff(root)
        return {'shutdown_pending':True}
    inventory = AudioInventory(root)
    if action in ('status','stop'):
        busy = worker_busy(root)
        jobs = AdminJobs(root)
        job = current_job(jobs,busy)
        if action == 'stop':
            if job.get('status')!='running' or job['id']!=data.get('job'):
                raise ValueError('Cette tâche a déjà changé. Actualiser son état.')
            atomic_json(jobs.folder/'jobs'/job['id']/'mobile-stop.json',{'stop':True})
            return {'stopping':True}
        return dict(books=[dict(id=key,title=book['title']) for key,book in inventory.books().items()],
                    busy=busy,shutdown_pending=shutdown_pending(root),job=job)
    if action not in ('inventory','listen','approve'):
        raise ValueError('Action d’administration inconnue.')
    book = data.get('book')
    mode = data.get('mode')
    if not isinstance(book,str) or book not in inventory.books() or mode not in ('automatic','interactive'):
        raise ValueError('Conte ou mode inconnu.')
    if action == 'approve':
        with worker_operation(root):
            inventory.approve_previews(book)
        return {'approved':True}
    if action == 'listen':
        row = selected_row(inventory.rows(book,mode=='automatic'),data)
        if row['status'] != 'ready':
            raise ValueError('Ce fichier audio n’est pas validé.')
        with open(row['plan']['output_file'],'rb') as audio:
            shutil.copyfileobj(audio,sys.stdout.buffer)
        return None
    by_mode = {name:inventory.rows(book,name=='automatic') for name in ('interactive','automatic')}
    summaries = {name:dict(total=len(rows),ready=sum(row['status']=='ready' for row in rows),
                           first=dict(id=rows[0]['plan']['segment_id'],status=rows[0]['status']))
                 for name,rows in by_mode.items()}
    return dict(approved=inventory.preview_approved(book),
                modes=summaries,
                tones=list(Content.read(root/'audio/emotion_profiles.json')['profiles']),
                rows=[dict(id=row['plan']['segment_id'],rank=row['rank'],variant=row['variant'],
                           status=row['status'],reason=row['reason'][:1000],text=row['plan']['text'],
                           spans=[dict(text=span['text'],emotion=span['emotion']) for span in row['voice_spans']])
                      for row in by_mode[mode]])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--threads',type=int,default=4,choices=range(1,33))
    parser.add_argument('--supervise',help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.supervise:
            supervise(ROOT,args.threads,decode_command('conte-admin-v1 '+args.supervise))
            return 0
        data = decode_command(os.environ.get('SSH_ORIGINAL_COMMAND',''))
        response = dispatch(ROOT,args.threads,data)
        if response is not None:
            print(json.dumps(response,ensure_ascii=False),flush=True)
        return 0
    except Exception as exc:
        if args.supervise:
            print(json.dumps({'error':str(exc)}),flush=True)
        else:
            print(str(exc),file=sys.stderr,flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
