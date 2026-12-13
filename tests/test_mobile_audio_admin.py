import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from engine.audio_admin import AdminJobs
from engine.mobile_audio_admin import decode_command, job_request
from engine.remote_audio_worker import acknowledge, schedule_poweroff, shutdown_pending, worker_operation
from tools.generate_story_audio import parser, plans_for_book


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
        jobs.resume.assert_called_once_with(shutdown_when_idle=False,skip_ready=True)

    def test_completion_plans_only_incomplete_segments_and_omits_complete_mode(self):
        def row(identifier, status):
            return dict(plan=dict(segment_id=identifier),status=status)

        with tempfile.TemporaryDirectory() as temp:
            jobs = AdminJobs(temp,worker_threads=4)
            with patch('engine.audio_admin.AudioInventory') as inventory, \
                 patch('engine.audio_admin.Content.read',return_value={'profiles':{}}), \
                 patch.object(jobs,'start',side_effect=lambda label,intent,specifications: specifications(Path(temp))):
                inventory.return_value.rows.side_effect = lambda book,mode: (
                    [row('automatic-ready','ready'),row('automatic-missing','missing'),row('automatic-failed','failed')]
                    if mode else [row('interactive-ready','ready')])
                specs = jobs.start_audio('test',both=True,skip_ready=True)
                self.assertEqual(len(specs),1)
                command = specs[0]['command']
                self.assertIn('--automatic',command)
                self.assertEqual([command[i+1] for i,value in enumerate(command) if value=='--include-segment-id'],
                                 ['automatic-missing','automatic-failed'])
                self.assertEqual(specs[0]['progress_total'],2)
                self.assertIsNone(jobs.start_audio('test',first=True,skip_ready=True))
                self.assertEqual(jobs.start.call_count,1)

    def test_bulk_selection_keeps_plan_order_and_refuses_an_id_from_the_other_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            args = parser().parse_args(['--automatic','--output-dir',temp])
            plan = plans_for_book(args)
            args.include_segment_id = [plan[2]['segment_id'],plan[0]['segment_id']]
            actual = plans_for_book(args)
            self.assertEqual(actual,[plan[0],plan[2]])
            args.automatic = False
            with self.assertRaisesRegex(ValueError,'Variante audio inconnue'):
                plans_for_book(args)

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
