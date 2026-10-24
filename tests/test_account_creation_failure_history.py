"""失败原因固定字段及追加历史；仅临时目录与虚构异常。"""
import json
import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from account_creation.api_diagnostics import ApiDiagnostic, attach_diagnostic, error_diagnostic
from account_creation.failure_history import record_failure
from account_creation.ui_diagnostics import diagnose, ui_step


class FailureHistoryTests(unittest.TestCase):
    def test_diagnostic_context_survives_wrapping_without_raw_message(self):
        try:
            with ui_step('home_avatar'):
                raise PlaywrightTimeout('private-password private-control-url')
        except PlaywrightTimeout as original:
            wrapped = diagnose(RuntimeError('generic'), 'workflow', source=original)
        diagnostic = ApiDiagnostic.decode(error_diagnostic(wrapped))
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('home_avatar', 'ui_timeout'))
        self.assertNotIn('private', diagnostic.encode())

    def test_existing_specific_diagnostic_is_preserved(self):
        error = attach_diagnostic(RuntimeError('private'), 'remember_locate', 'ui_structure')
        diagnose(error, 'workflow')
        self.assertEqual(error.diagnostic.stage, 'remember_locate')

    def test_assertion_timeout_and_mismatch_are_distinct(self):
        self.assertEqual(diagnose(AssertionError('Timeout 100ms exceeded'), 'home_main').diagnostic.reason, 'ui_timeout')
        self.assertEqual(diagnose(AssertionError('expected one'), 'home_main').diagnostic.reason, 'ui_mismatch')

    def test_history_appends_each_attempt_without_private_data(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder)/'tasks.sqlite3'
            diagnostic = ApiDiagnostic('remember_locate', 'ui_obscured').encode()
            record_failure(database, 'fictional-env', 76, 'failed', diagnostic)
            record_failure(database, 'fictional-env', 76, 'failed', ApiDiagnostic('home_main', 'ui_timeout').encode())
            files = list((Path(folder)/'failures').glob('*.jsonl'))
            self.assertEqual(len(files), 1)
            records = [json.loads(line) for line in files[0].read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]['diagnostic']['reason'], 'ui_obscured')
            self.assertEqual(records[1]['diagnostic']['stage'], 'home_main')
            self.assertEqual(set(records[0]), {'time','row','outcome','diagnostic'})
            self.assertNotIn('fictional-env', files[0].read_text(encoding='utf-8'))

    def test_invalid_diagnostic_does_not_create_history(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                record_failure(Path(folder)/'tasks.sqlite3', 'fictional-env', 76, 'failed', 'private-raw-error')
            self.assertEqual(list(Path(folder).iterdir()), [])
