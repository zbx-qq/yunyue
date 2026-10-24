"""External AdsPower credentials stay scoped to one explicit queue invocation."""
from contextlib import ExitStack, nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from task_queue import account_worker


class AccountQueueCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.key_file = self.root / 'key.txt'
        self.key_file.write_text('fixture-new-key\n', encoding='utf-8-sig')
        self.config_file = self.root / 'queue.json'
        self.config = {'google': {}, 'adapter': 'fixture:create',
                       'database': str(self.root / 'queue.sqlite3'),
                       'execution': {'api_key_file': str(self.key_file)}}

    def invoke(self, mode='--run-once', *, factory=None, run=None):
        self.config_file.write_text(json.dumps(self.config), encoding='utf-8')
        output = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(patch.object(account_worker, 'SheetClient'))
            store_class = stack.enter_context(patch.object(account_worker, 'AccountStore'))
            store = store_class.return_value
            store.database = self.root / 'queue.sqlite3'
            store.lock_directory = self.root / 'locks'
            store.counts.return_value = {}
            loader = stack.enter_context(patch.object(account_worker, 'load_adapter', side_effect=factory))
            runner = stack.enter_context(patch.object(account_worker, 'AccountRunner')).return_value
            runner.run_once.side_effect = run
            runner.run_once.return_value = {}
            stack.enter_context(patch.object(account_worker, 'environment_lock', return_value=nullcontext()))
            result = account_worker.main(['--config', str(self.config_file), mode])
        return result, output.getvalue(), loader, store_class

    def test_key_available_to_factory_and_execution_then_restored(self):
        seen = []
        def factory(*args):
            seen.append(os.environ.get('ADSPOWER_API_KEY'))
            return Mock()
        def run():
            seen.append(os.environ.get('ADSPOWER_API_KEY'))
            return {}
        with patch.dict(os.environ, {'ADSPOWER_API_KEY': 'fixture-original'}):
            result, output, _, _ = self.invoke(factory=factory, run=run)
            self.assertEqual(os.environ['ADSPOWER_API_KEY'], 'fixture-original')
        self.assertEqual(result, 0)
        self.assertEqual(seen, ['fixture-new-key', 'fixture-new-key'])
        self.assertNotIn('fixture-new-key', output)

    def test_factory_failure_restores_absent_environment(self):
        with patch.dict(os.environ):
            os.environ.pop('ADSPOWER_API_KEY', None)
            result, output, _, store = self.invoke(factory=Mock(side_effect=RuntimeError('fixture-new-key')))
            self.assertNotIn('ADSPOWER_API_KEY', os.environ)
        self.assertEqual(result, 2)
        self.assertNotIn('fixture-new-key', output)
        store.assert_not_called()

    def test_status_and_sync_do_not_need_or_load_api_key(self):
        self.key_file.unlink()
        for mode in ('--status', '--sync-only'):
            with self.subTest(mode=mode), patch.dict(os.environ, {'ADSPOWER_API_KEY': 'fixture-original'}):
                result, _, loader, _ = self.invoke(mode)
                self.assertEqual(result, 0)
                self.assertEqual(os.environ['ADSPOWER_API_KEY'], 'fixture-original')
                loader.assert_not_called()

    def test_bad_file_stops_before_adapter_or_store_without_exposing_content(self):
        for value in ('', 'private-value\nsecond-line', 'private value', '非ASCII'):
            self.key_file.write_text(value, encoding='utf-8')
            with self.subTest(value=value), patch.dict(os.environ, {'ADSPOWER_API_KEY': 'fixture-original'}):
                result, output, loader, store = self.invoke()
                self.assertEqual(result, 2)
                loader.assert_not_called()
                store.assert_not_called()
                self.assertNotIn('private', output)
                self.assertEqual(os.environ['ADSPOWER_API_KEY'], 'fixture-original')

    def test_old_config_keeps_existing_environment_credentials(self):
        self.config['execution'].pop('api_key_file')
        seen = []
        with patch.dict(os.environ, {'ADSPOWER_API_KEY': 'fixture-original'}):
            result, _, _, _ = self.invoke(factory=lambda *args: seen.append(os.environ.get('ADSPOWER_API_KEY')) or Mock())
            self.assertEqual(os.environ['ADSPOWER_API_KEY'], 'fixture-original')
        self.assertEqual(result, 0)
        self.assertEqual(seen, ['fixture-original'])

    def test_interruption_restores_original_environment(self):
        with patch.dict(os.environ, {'ADSPOWER_API_KEY': 'fixture-original'}):
            result, _, _, _ = self.invoke(run=Mock(side_effect=KeyboardInterrupt()))
            self.assertEqual(os.environ['ADSPOWER_API_KEY'], 'fixture-original')
        self.assertEqual(result, 130)

    def test_relative_and_missing_paths_fail_without_adapter(self):
        for path in ('key.txt', str(self.root / 'missing.txt')):
            self.config['execution']['api_key_file'] = path
            result, output, loader, store = self.invoke()
            self.assertEqual(result, 2)
            loader.assert_not_called()
            store.assert_not_called()
            self.assertNotIn(path, output)


if __name__ == '__main__':
    unittest.main()
