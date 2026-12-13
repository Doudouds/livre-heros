import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from engine.mobile_audio_admin import decode_command, job_request
from engine.remote_audio_worker import acknowledge, schedule_poweroff, shutdown_pending, worker_operation


class MobileAudioAdminTests(unittest.TestCase):
    def test_forced_command_only_accepts_the_app_protocol(self):
        request = {'action':'status'}
        token = base64.urlsafe_b64encode(json.dumps(request).encode()).decode().rstrip('=')
        self.assertEqual(decode_command(f'conte-admin-v1 {token}'),request)
        for invalid in ('', 'sh', f'conte-admin-v1 {token}\nstatus', f'conte-admin-v1 {token} other'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_command(invalid)

    def test_retake_passes_only_validated_audio_fields_to_admin_jobs(self):
        jobs = Mock()
        data = dict(action='retake',book='roi_grenouille',mode='automatic',segment='test',
                    spans=[2,4],emotion='default',shutdown_when_idle=True)
        book, start = job_request(data,jobs)
        self.assertEqual(book,'roi_grenouille')
        start()
        jobs.start_audio.assert_called_once_with(book,automatic=True,segment_id='test',regenerate=True,
                                                 spans=[2,4],emotion='default')
        with self.assertRaises(ValueError):
            job_request(dict(data,book='../roi_grenouille'),jobs)
        with self.assertRaises(ValueError):
            job_request(dict(data,spans=[True]),jobs)

    def test_mobile_resume_requires_the_latest_job_and_keeps_shutdown_explicit(self):
        jobs = Mock()
        jobs.current = {'intent':{'book_id':'roi_grenouille','shutdown_when_idle':True}}
        with patch('engine.mobile_audio_admin.current_job',return_value={'can_resume':True,'id':'latest'}):
            with self.assertRaises(ValueError):
                job_request({'action':'resume','job':'older'},jobs)
            book, start = job_request({'action':'resume','job':'latest'},jobs)
        self.assertEqual(book,'roi_grenouille')
        start()
        jobs.resume.assert_called_once_with(shutdown_when_idle=False)

    def test_shutdown_uses_fixed_command_and_shares_generation_lock(self):
        with tempfile.TemporaryDirectory() as temp, patch('engine.remote_audio_worker.subprocess.run') as run:
            with worker_operation(temp), self.assertRaises(RuntimeError):
                schedule_poweroff(temp)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1,'sudo',stderr='Permission refusée')
            with self.assertRaisesRegex(ValueError,'Permission refusée'):
                schedule_poweroff(temp)
            self.assertFalse(shutdown_pending(temp))
            run.side_effect = None
            schedule_poweroff(temp)
            self.assertEqual(run.call_args.args[0],['sudo','-n','/usr/sbin/shutdown','-h','+1'])
            self.assertTrue(shutdown_pending(temp))
            with self.assertRaises(ValueError), worker_operation(temp):
                self.fail('La génération doit attendre la fin de l’extinction.')

    def test_sync_receipt_only_acknowledges_archived_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            results = root/'.remote_admin/results'
            results.mkdir(parents=True)
            for name, point in [('a',800),('b',900)]:
                (results/f'{name}.json').write_text(json.dumps({'book':'test','through_ns':point}),encoding='utf-8')
            acknowledge(root,'test','b')
            acknowledge(root,'test','a')
            marker = root/'.remote_admin/sync/test.json'
            self.assertEqual(json.loads(marker.read_text(encoding='utf-8'))['last_synced_ns'],900)
            with self.assertRaises(ValueError):
                acknowledge(root,'wrong_book','b')


if __name__ == '__main__':
    unittest.main()
