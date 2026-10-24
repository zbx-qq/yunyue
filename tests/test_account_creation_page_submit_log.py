"""固定提交事件落盘和脱敏；只有临时文件，无真实页面或环境。"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from account_creation.page_submit_log import PageSubmitLog


class PageSubmitLogTests(unittest.TestCase):
    def test_append_attempts_and_recover_only_fixed_failure_code(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            workflow = Path(folder) / ('a'*64 + '.json')
            log = PageSubmitLog(workflow)
            log('precheck_started')
            log('failed', reason='page_submit_precheck')
            resumed = PageSubmitLog(workflow)
            self.assertEqual(resumed.previous_failure, 'page_submit_precheck')
            resumed('resume_check')
            rows = [json.loads(line) for line in log.path.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]['attempt'], rows[1]['attempt'])
            self.assertNotEqual(rows[0]['attempt'], rows[2]['attempt'])
            self.assertEqual(set(rows[0]), {'time','attempt','event'})
            self.assertEqual(set(rows[1]), {'time','attempt','event','reason'})

    def test_rejects_arbitrary_messages_without_writing_them(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as output:
            log = PageSubmitLog(Path(folder)/('b'*64+'.json'))
            with self.assertRaises(ValueError):
                log('private-secret')
            with self.assertRaises(ValueError):
                log('failed', reason='private-secret')
            self.assertFalse(log.path.exists())
            self.assertNotIn('private-secret', output.getvalue())

    def test_corrupted_old_log_does_not_interrupt_execution(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            workflow = Path(folder)/('c'*64+'.json')
            log = PageSubmitLog(workflow)
            log.path.parent.mkdir()
            log.path.write_text('broken\n[]\nnull\n{"event":"failed","reason":[]}\n'
                                '{"event":"failed","reason":"private-secret"}\n',encoding='utf-8')
            resumed = PageSubmitLog(workflow)
            self.assertIsNone(resumed.previous_failure)
            resumed('resume_check')

    def test_disk_failure_warns_without_throwing_into_business(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as output:
            log = PageSubmitLog(Path(folder)/('d'*64+'.json'))
            with patch('account_creation.page_submit_log.os.fsync', side_effect=OSError('private-secret')):
                log('click_started')
                log('click_returned')
            self.assertTrue(log.click_started)
            self.assertTrue(log.click_returned)
            self.assertEqual(output.getvalue().count('落盘失败'), 1)
            self.assertNotIn('private-secret', output.getvalue())
