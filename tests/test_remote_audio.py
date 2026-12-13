import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import tarfile
from unittest.mock import MagicMock, patch, PropertyMock
from types import SimpleNamespace

from engine.remote_audio import (create_source_archive, load_config, run_remote, safe_extract, schedule_shutdown,
                                 install_ready_audio, localize_result_paths, localize_receipt_identities)
from audio.tts_batch import atomic_json, atomic_wave, digest, file_hash, receipt_path, write_receipt, PCM
from engine.remote_audio_worker import changed_files
import engine.remote_audio_worker as worker
from engine.audio_admin import AdminJobs, AudioInventory
from engine.content import ROOT


class RemoteAudioTests(unittest.TestCase):
    def ready_audio(self, root, receipt_root=None):
        book = root/'audio/experiments/book'
        target = book/'files/segment.wav'
        component = book/'cache/profile/components/part.wav'
        recipe = component.parent.parent/'recipe.json'
        voice = root/'chatterbox/Recording.wav'
        pcm = PCM(8000,b'\0\0'*8000)
        for path in (target,component,voice):
            atomic_wave(path,pcm)
        atomic_json(recipe,dict(palette_sha256='palette',model='test',environment={},torch_threads=4))
        write_receipt(component,'component',pcm,verification=dict(passed=True))
        part = str(component) if receipt_root is None else receipt_root+'/'+component.relative_to(root).as_posix()
        write_receipt(target,'segment',pcm,segment_id='segment',text='Une phrase correcte.',voice_sha256=file_hash(voice),
                      verification=dict(passed=True,final_review_required=True,review_verifier='Whisper Medium'),
                      components=[dict(file=part,sha256=file_hash(component))])
        return target,component,recipe

    def test_worker_exports_only_a_ready_audio_and_its_proofs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            target,component,recipe = self.ready_audio(root)
            report = root/'reports/book/generation_status.json'
            record = dict(segment_id='segment',status='generating',output_file=str(target),sha256=file_hash(target))
            atomic_json(report,dict(segments=[record]))
            with self.assertRaisesRegex(ValueError,'pas encore prêt'):
                worker.export_ready_audio(root,'book',str(report),'segment',io.BytesIO())
            record['status'] = 'ready'
            atomic_json(report,dict(segments=[record]))
            stream = io.BytesIO()
            worker.export_ready_audio(root,'book',str(report),'segment',stream)
            stream.seek(0)
            with tarfile.open(fileobj=stream,mode='r:gz') as archive:
                expected = (target,receipt_path(target),component,receipt_path(component),recipe)
                self.assertEqual(set(archive.getnames()),{path.relative_to(root).as_posix() for path in expected})

    def test_live_audio_is_installed_before_the_generation_process_finishes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worker_root = root/'worker'
            laptop = root/'laptop'
            ready = threading.Event()
            receipt_times = []
            remote_root = '/home/worker/project'
            target,component,recipe = self.ready_audio(worker_root,remote_root)
            local = laptop/target.relative_to(worker_root)
            voice = worker_root/'chatterbox/Recording.wav'
            atomic_wave(laptop/'chatterbox/Recording.wav',PCM(8000,b'\0\0'*8000))
            bundle = io.BytesIO()
            with tarfile.open(fileobj=bundle,mode='w:gz') as archive:
                for path in (target,receipt_path(target),component,receipt_path(component),recipe):
                    archive.add(path,arcname=path.relative_to(worker_root).as_posix(),recursive=False)
            plan = dict(book='book',segment_id='segment',output_file=str(local),text='Une phrase correcte.',
                        spans=[{}],palette_sha256='palette')
            config = dict(target='worker',root=remote_root,python='/home/worker/python',threads=4)

            def receive(*args):
                installed = install_ready_audio(*args)
                ready.set()
                return installed

            def output():
                yield 'Audio prêt : segment\n'
                self.assertTrue(ready.wait(8),'Le WAV n’est pas rapatrié pendant la tâche.')
                proof = json.loads(receipt_path(local).read_text(encoding='utf-8'))
                self.assertEqual(proof['voice_sha256'],file_hash(voice))
                self.assertEqual(file_hash(local),file_hash(target))
                self.assertEqual(Path(proof['components'][0]['file']),laptop/component.relative_to(worker_root))
                self.assertNotEqual(proof['identity'],'segment')
                receipt_times.append(receipt_path(local).stat().st_mtime_ns)

            def run(command, **kwargs):
                if command[0]=='ssh' and ' export ' in command[-1]:
                    kwargs['stdout'].write(bundle.getvalue())
                if command[0]=='scp' and 'remote-result-' in command[-1]:
                    Path(command[-1]).write_bytes(bundle.getvalue())
                return SimpleNamespace(returncode=0)

            process = MagicMock()
            process.__enter__.return_value = SimpleNamespace(stdout=output(),wait=lambda:0)
            with patch('engine.remote_audio.load_config',return_value=config), \
                 patch('engine.remote_audio.local_audio_plans',return_value={'segment':plan}), \
                 patch('engine.remote_audio.shutil.which',return_value='ssh'), \
                 patch('engine.remote_audio.checked_ssh'), \
                 patch('engine.remote_audio.subprocess.Popen',return_value=process), \
                 patch('engine.remote_audio.subprocess.run',side_effect=run), \
                 patch('engine.remote_audio.install_ready_audio',side_effect=receive):
                self.assertEqual(run_remote(laptop,None,'a'*32,'book',['--book','book']),0)
            self.assertEqual(file_hash(local),file_hash(target))
            self.assertNotEqual(json.loads(receipt_path(local).read_text(encoding='utf-8'))['identity'],'segment')
            self.assertEqual(receipt_times,[receipt_path(local).stat().st_mtime_ns])

    def test_source_archive_contains_live_code_but_not_platform_caches(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('audio','engine','tools','content/books','chatterbox',
                         'audio/runtime/asr_dependencies','audio/experiments/book/files'):
                (root/name).mkdir(parents=True,exist_ok=True)
            (root/'audio/tts_batch.py').write_text('code',encoding='utf-8')
            (root/'engine/remote_audio_worker.py').write_text('worker',encoding='utf-8')
            (root/'tools/generate_story_audio.py').write_text('generator',encoding='utf-8')
            (root/'content/books/book.json').write_text('{}',encoding='utf-8')
            (root/'audio/runtime/asr_dependencies/platform.pyd').write_text('windows',encoding='utf-8')
            (root/'audio/experiments/book/files/old.wav').write_bytes(b'audio')
            (root/'audio/emotion_profiles.json').write_text('{}',encoding='utf-8')
            (root/'audio/generation_settings.json').write_text(json.dumps(
                {'asr_review_model':r'audio\runtime\asr_models\medium'}),encoding='utf-8')
            (root/'config.json').write_text('{}',encoding='utf-8')
            archive_path = root/'source.tar.gz'
            create_source_archive(root,archive_path)
            with tarfile.open(archive_path,'r:gz') as archive:
                names=set(archive.getnames())
                self.assertIn('engine/remote_audio_worker.py',names)
                self.assertIn('content/books/book.json',names)
                self.assertNotIn('audio/runtime/asr_dependencies/platform.pyd',names)
                self.assertNotIn('audio/experiments/book/files/old.wav',names)
                settings=json.load(archive.extractfile('audio/generation_settings.json'))
                self.assertEqual(settings['asr_review_model'],'audio/runtime/asr_models/medium')

    def test_local_extraction_rejects_paths_outside_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            archive_path=root/'unsafe.tar'
            with tarfile.open(archive_path,'w:gz') as archive:
                member=tarfile.TarInfo('../outside.txt')
                member.size=1
                import io
                archive.addfile(member,io.BytesIO(b'x'))
            with self.assertRaises(ValueError):
                safe_extract(archive_path,root)

    def test_returned_worker_paths_are_rebased_to_local_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            report=root/'reports/admin/jobs/request/status.json'
            report.parent.mkdir(parents=True)
            report.write_text(json.dumps({'components':[{'file':'/home/worker/project/audio/part.wav'}],
                                          'message':'/home/worker/projectile stays text'}),encoding='utf-8')
            localize_result_paths([report],root,'/home/worker/project')
            value=json.loads(report.read_text(encoding='utf-8'))
            self.assertEqual(Path(value['components'][0]['file']),root/'audio/part.wav')
            self.assertEqual(value['message'],'/home/worker/projectile stays text')

    def test_returned_receipt_identity_is_rebased_to_local_output_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            target=root/'audio/out.wav';target.parent.mkdir()
            component=root/'audio/cache/profile/components/part.wav';component.parent.mkdir(parents=True)
            atomic_wave(target,PCM(8000,b'\0\0'*8000))
            atomic_wave(component,PCM(8000,b'\1\0'*8000))
            recipe=dict(palette_sha256='palette',model={'repo':'test'},environment={'versions':{'torch':'test'}},torch_threads=2)
            recipe_path=component.parent.parent/'recipe.json'
            atomic_json(recipe_path,recipe)
            plan=dict(book='book',segment_id='segment',text='Une phrase correcte.',output_file=str(target),
                      palette_sha256='palette',spans=[dict(emotion='neutral')])
            remote_plan={**plan,'output_file':'/home/worker/project/audio/out.wav'}
            voice='voice-sha'
            remote_profile=digest(dict(plan=remote_plan,voice=voice,model=recipe['model'],
                                       environment=recipe['environment'],threads=recipe['torch_threads'],
                                       pipeline='faithful-styled-v1'))
            remote_identity=digest(dict(profile=remote_profile,text=plan['text'],segment_id=plan['segment_id']))
            receipt=dict(identity=remote_identity,profile=remote_profile,sha256=file_hash(target),
                         segment_id='segment',text=plan['text'],voice_sha256=voice,tone_overrides={},
                         components=[dict(file=str(component),sha256=file_hash(component))],
                         verification=dict(passed=True,final_review_required=True,review_verifier='Whisper Medium'))
            atomic_json(receipt_path(target),receipt)

            class FakeContent:
                def __init__(self,project):
                    self.config={'book_audio_roots':{'book':'audio'}}
                @staticmethod
                def read(path):
                    return json.loads(Path(path).read_text(encoding='utf-8'))
            class FakeParser:
                @staticmethod
                def parse_args(args):
                    return SimpleNamespace(book='book')
            with patch('engine.remote_audio.Content',FakeContent), \
                 patch('tools.generate_story_audio.parser',return_value=FakeParser()), \
                 patch('tools.generate_story_audio.plans_for_book',return_value=[plan]):
                localize_receipt_identities([receipt_path(target)],root,['--book','book'])

            updated=json.loads(receipt_path(target).read_text(encoding='utf-8'))
            local_profile=digest(dict(plan=plan,voice=voice,model=recipe['model'],
                                      environment=recipe['environment'],threads=recipe['torch_threads'],
                                      pipeline='faithful-styled-v1'))
            self.assertNotEqual(updated['identity'],remote_identity)
            self.assertEqual(updated['profile'],local_profile)

    def test_worker_config_and_targeted_report_delta(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            config_path=root/'worker.json'
            config_path.write_text(json.dumps({'target':'edouard@debianPC',
                'root':'/home/edouard/livre-heros-worker',
                'python':'/home/edouard/livre-heros-worker/.venv-tts/bin/python','threads':4}),encoding='utf-8')
            self.assertEqual(load_config(config_path)['threads'],4)
            report=root/'reports/admin/jobs/request/interactive/generation_status.json'
            report.parent.mkdir(parents=True)
            report.write_text('{}',encoding='utf-8')
            paths=changed_files(root,'book',time.time_ns()-1_000_000_000,'request',str(report))
            self.assertIn(report,paths)

    def test_shutdown_is_scheduled_over_ssh_with_a_delay(self):
        with tempfile.TemporaryDirectory() as temp:
            config=Path(temp)/'worker.json'
            config.write_text(json.dumps({'target':'edouard@debianPC',
                'root':'/home/edouard/livre-heros-worker',
                'python':'/home/edouard/livre-heros-worker/.venv-tts/bin/python','threads':4}),encoding='utf-8')
            with patch('engine.remote_audio.checked_ssh') as checked:
                schedule_shutdown(config)
            args=checked.call_args.args
            self.assertEqual(args[0]['target'],'edouard@debianPC')
            self.assertIn(' -m engine.remote_audio_worker shutdown --root ',args[1])
            self.assertTrue(args[1].endswith('/home/edouard/livre-heros-worker'))
            self.assertEqual(checked.call_args.kwargs['timeout'],15)

    def test_remote_run_bootstraps_worker_before_invoking_module(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'engine').mkdir()
            (root/'engine/remote_audio_worker.py').write_text('worker',encoding='utf-8')
            config=root/'sessions/audio_worker.json'
            config.parent.mkdir()
            config.write_text(json.dumps({'target':'edouard@debianPC',
                'root':'/home/edouard/livre-heros-worker',
                'python':'/home/edouard/livre-heros-worker/.venv-tts/bin/python','threads':4}),encoding='utf-8')
            calls=[]

            def fake_run(command, **kwargs):
                calls.append(command)
                if command[0]=='ssh':
                    return type('Result',(),{'returncode':0})()
                if command[0]=='scp' and command[-1].endswith('remote-result-'+'a'*32+'.tar.gz'):
                    import io
                    result=json.dumps({'components':[{'file':'/home/edouard/livre-heros-worker/audio/part.wav'}]}).encode()
                    with tarfile.open(command[-1],'w:gz') as archive:
                        member=tarfile.TarInfo('audio/experiments/book/files/segment.wav.json')
                        member.size=len(result)
                        archive.addfile(member,io.BytesIO(result))
                return type('Result',(),{'returncode':0})()

            def fake_popen(command, **kwargs):
                calls.append(command)
                process = MagicMock()
                process.__enter__.return_value = SimpleNamespace(stdout=[],wait=lambda:0)
                return process

            with patch('engine.remote_audio.shutil.which',return_value='ssh'), \
                 patch('engine.remote_audio.checked_ssh'), \
                 patch('engine.remote_audio.subprocess.Popen',side_effect=fake_popen), \
                 patch('engine.remote_audio.subprocess.run',side_effect=fake_run):
                self.assertEqual(run_remote(root,config,'a'*32,'book',['--book','book']),0)

            returned=root/'audio/experiments/book/files/segment.wav.json'
            self.assertEqual(Path(json.loads(returned.read_text(encoding='utf-8'))['components'][0]['file']),
                             root/'audio/part.wav')

            bootstrap=next(i for i,call in enumerate(calls)
                           if call[0]=='scp' and call[-2].endswith('remote_audio_worker.py'))
            invoke=next(i for i,call in enumerate(calls)
                        if call[0]=='ssh' and 'engine.remote_audio_worker' in call[-1])
            self.assertLess(bootstrap,invoke)

    def test_admin_routes_selected_tone_to_remote_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            config=Path(temp)/'worker.json'
            config.write_text(json.dumps({'target':'edouard@debianPC',
                'root':'/home/edouard/livre-heros-worker',
                'python':'/home/edouard/livre-heros-worker/.venv-tts/bin/python','threads':4}),encoding='utf-8')
            row=AudioInventory().rows('roi_grenouille')[0]
            jobs=AdminJobs(ROOT)
            with patch.object(AdminJobs,'remote_config_path',new_callable=PropertyMock,return_value=config), \
                 patch.object(jobs,'start') as start:
                jobs.start_audio('roi_grenouille',segment_id=row['plan']['segment_id'],regenerate=True,
                                 spans=[2],emotion='joie',shutdown_when_idle=True)
                intent=start.call_args.args[1]
                specs=start.call_args.args[2](ROOT/'reports/admin/fake-remote-job')
            self.assertTrue(intent['shutdown_when_idle'])
            command=specs[0]['command']
            self.assertEqual(command[:3],[sys.executable,'-m','engine.remote_audio'])
            self.assertIn('--span',command)
            self.assertIn('joie',command)
            self.assertEqual(specs[0]['remote']['target'],'edouard@debianPC')

    def test_remote_worker_separates_its_options_from_generator_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(worker,'run',return_value=0) as run:
                result=worker.main(['run','--root',temp,'--request-id','a'*32,
                    '--book','roi_grenouille','--source-archive','source.tar.gz',
                    '--report-path',temp+'/reports/status.json','--',
                    '--book','roi_grenouille','--dry-run'])
            self.assertEqual(result,0)
            self.assertEqual(run.call_args.args[-1],['--book','roi_grenouille','--dry-run'])


if __name__=='__main__':
    unittest.main()
