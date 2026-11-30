import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
import tarfile
from unittest.mock import patch, PropertyMock
from types import SimpleNamespace

from engine.remote_audio import (create_source_archive, load_config, run_remote, safe_extract, schedule_shutdown,
                                 localize_result_paths, localize_receipt_identities)
from audio.tts_batch import atomic_json, atomic_wave, digest, file_hash, receipt_path, PCM
from engine.remote_audio_worker import changed_files
import engine.remote_audio_worker as worker
from engine.audio_admin import AdminJobs, AudioInventory
from engine.content import ROOT


class RemoteAudioTests(unittest.TestCase):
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
            self.assertIn('sudo -n systemd-run',args[1])
            self.assertIn('--on-active=30s',args[1])
            self.assertIn('/usr/bin/systemctl poweroff',args[1])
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

            with patch('engine.remote_audio.shutil.which',return_value='ssh'), \
                 patch('engine.remote_audio.checked_ssh'), \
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
                                 spans=[2],emotion='joie',shutdown_after_success=True)
                intent=start.call_args.args[1]
                specs=start.call_args.args[2](ROOT/'reports/admin/fake-remote-job')
            self.assertTrue(intent['shutdown_after_success'])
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
