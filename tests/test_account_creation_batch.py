"""批量测试只用虚构资料、临时索引和假执行器；不连接真实服务或读取图片池。"""
import io
import multiprocessing
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

from account_creation import batch
from account_creation.batch_state import BatchStateError, BatchStore
from account_creation.profiles import ProfileCreationError, ProfileCreationUncertain
from shared.environment_lock import EnvironmentInUse, environment_lock


def source(count=3):
    return '\n'.join(f'person{i}@example.test mail-pass-{i} First Family{i} '
                     f'192.0.2.{i}:1080:proxy-user:proxy-pass' for i in range(1, count + 1))


def fake_success(environment, config, options):
    return SimpleNamespace(environment_id=environment, facebook_home_status='opened')


class FakeCloser:
    def close_completed(self, environment):
        pass


def spawn_worker(account, options, database, token, workers):
    """真正 spawn 子进程，但业务/关闭完全替换；临时事件表验证重叠和并发上限。"""
    def login(environment, config, options):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (account.row, 'start'))
        time.sleep(.18)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (account.row, 'end'))
        if account.row == 2:
            raise ValueError('fake-secret-never-log')
        return fake_success(environment, config, options)
    return batch.execute_account(account, options, database, token, workers, login=login, client=FakeCloser())


def cadence_worker(account, options, database, token, workers, *, on_window_opened):
    def event(phase):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO launch_events VALUES (?,?,?)', (account.row, phase, time.monotonic()))
    def login(environment, config, options):
        event('start')
        time.sleep(.2)  # 启动前准备耗时不能算作窗口已打开后的15秒。
        event('opened')
        on_window_opened()
        if account.row == 1:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                with closing(sqlite3.connect(database)) as db:
                    count = db.execute("SELECT count(*) FROM launch_events WHERE phase='opened'").fetchone()[0]
                if count == 3:
                    break
                time.sleep(.02)
            else:
                raise AssertionError('later tasks waited for first completion')
        event('end')
        if account.row == 2:
            raise ValueError('fake failure after opening')
        return fake_success(environment, config, options)
    return batch.execute_account(account, options, database, token, workers, login=login, client=FakeCloser())


def interrupted_worker(account, options, database, token, workers, *, on_window_opened):
    if account.row == 1:
        os._exit(3)
    def login(environment, config, options):
        if account.row == 2:
            raise ValueError('failure before opening')
        return fake_success(environment, config, options)
    return batch.execute_account(account, options, database, token, workers, login=login, client=FakeCloser())


def retry_spawn_worker(account, options, database, token, workers, *, on_window_opened):
    """真实子进程/通知通道；网页、关闭及重试等待均以临时事件替代。"""
    attempts = []
    def event(phase, value):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO retry_events VALUES (?,?,?)', (account.row, phase, value))
    def login(environment, config, options, **kwargs):
        attempts.append(environment)
        event('attempt', len(attempts))
        kwargs['on_window_opened']()
        if account.row == 2 or len(attempts) < 4:
            raise ValueError('fake-secret')
        return fake_success(environment, config, options)
    with patch.object(batch, '_login', side_effect=login), patch.object(batch, 'BatchClient', return_value=FakeCloser()), \
            patch.object(batch.time, 'sleep', side_effect=lambda seconds: event('wait', seconds)), redirect_stdout(io.StringIO()):
        return batch.execute_with_retries(account, options, database, token, workers, on_window_opened=on_window_opened)


class BatchTests(unittest.TestCase):
    def test_rows_selects_only_five_from_full_input_in_original_order(self):
        path = self.root / 'input.txt'
        path.write_text(source(55), encoding='utf-8')
        completed = [batch.BatchResult(i, f'env{i}', 'completed') for i in range(18, 23)]
        with patch.object(batch, 'BatchStore'), patch.object(batch, 'run_batch', return_value=completed) as run, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(batch.main(['--file', str(path), '--rows', '22', '20', '18', '19', '21',
                                         '--workers', '2', '--group-id', '0']), 0)
        accounts, options = run.call_args.args
        self.assertEqual([a.row for a in accounts], [18, 19, 20, 21, 22])
        original = batch.parse_accounts(source(55))
        self.assertEqual([a.fingerprint for a in accounts], [a.fingerprint for a in original[17:22]])
        self.assertEqual(run.call_args.kwargs['workers'], 2)
        self.assertIn('本次仅选择行：18 19 20 21 22；共 5 个', output.getvalue())

    def test_rows_missing_or_blank_line_rejects_all_before_store_or_run(self):
        path = self.root / 'input.txt'
        path.write_text(source(1) + '\n\n' + source(2).splitlines()[1], encoding='utf-8')
        for selected in (['1', '2'], ['1', '56']):
            with patch.object(batch, 'BatchStore') as store, patch.object(batch, 'run_batch') as run, redirect_stdout(io.StringIO()):
                self.assertEqual(batch.main(['--file', str(path), '--rows', *selected]), 2)
            store.assert_not_called()
            run.assert_not_called()

    def test_rows_rejects_duplicates_nonpositive_or_conflicting_modes(self):
        from contextlib import redirect_stderr
        for options in (['--rows','1','1'], ['--rows','0'], ['--rows','-1'],
                        ['--rows','1','--only-row','1'], ['--rows','1','--check-only'],
                        ['--rows','1','--bind-row','1','--environment-id','env1'],
                        ['--rows','1','--current-profile-name','Renamed Person']):
            with patch.object(batch, 'BatchStore') as store, patch.object(batch, 'read_accounts') as read, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    batch.main(['--file', 'unused.txt', *options])
            store.assert_not_called()
            read.assert_not_called()

    def test_current_display_name_preserves_original_task_fingerprint(self):
        import hashlib, json, os
        options = replace(self.options, current_profile_name='Renamed Person')
        rows = batch.parse_accounts(source(), options=options)
        self.assertEqual(rows[0].fingerprint, self.accounts[0].fingerprint)
        self.assertEqual(rows[0].config['full_name'], 'First Family1')
        # 与新增字段之前的摘要算法逐字保持兼容。
        binding = {k: v for k, v in vars(self.options).items() if k != 'current_profile_name'}
        binding.update(base_url=self.options.base_url.rstrip('/'),
                       avatar_directory=os.path.normcase(str(Path(self.options.avatar_directory).resolve())),
                       background_directory=os.path.normcase(str(Path(self.options.background_directory).resolve())))
        expected = hashlib.sha256(json.dumps([rows[0].config, binding], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(expected, rows[0].fingerprint)

    def test_current_display_name_requires_existing_environment_before_creation(self):
        options = replace(self.options, current_profile_name='Renamed Person')
        with self.assertRaises(BatchStateError):
            batch.prepare_account(self.accounts[0], options, self.store, self.client)
        self.client.create_profile.assert_not_called()
        self.reserve_mock.assert_not_called()
        self.assertIsNone(self.store.get(self.accounts[0].account))

    def test_current_display_name_checks_original_submission_before_any_actions(self):
        token = self.prepare()
        before = self.store.get(self.accounts[0].account)
        options = replace(self.options, current_profile_name='Renamed Person')
        from account_creation.registration import RegistrationReviewRequired
        with patch.object(batch, 'RegistrationState') as state:
            state.return_value.prepare.side_effect = RegistrationReviewRequired('missing original')
            with self.assertRaises(RegistrationReviewRequired):
                batch.prepare_account(self.accounts[0], options, self.store, self.client)
            state.return_value.prepare.assert_called_once_with(self.accounts[0].config, resume=True, require_submitted=True)
        self.assertEqual(self.store.get(self.accounts[0].account), before)
        self.assertEqual(self.client.create_profile.call_count, 1)

    def test_current_display_name_adapter_and_single_row_scope(self):
        options = replace(self.options, current_profile_name='Renamed Person')
        with patch('account_creation.webmail.login_webmail_in_environment') as login:
            batch._login('env1', self.accounts[0].config, options)
        self.assertEqual(login.call_args.kwargs['current_profile_name'], 'Renamed Person')
        self.assertEqual(login.call_args.args[1]['full_name'], 'First Family1')
        with self.assertRaises(batch.BatchInputError):
            batch.run_batch(self.accounts, options, store=self.store, client=self.client)
        self.client.create_profile.assert_not_called()

    def test_current_display_name_cli_requires_selected_row(self):
        from contextlib import redirect_stderr
        with patch.object(batch, 'BatchStore') as store, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                batch.main(['--file', 'unused.txt', '--current-profile-name', 'Renamed Person'])
        store.assert_not_called()

    def test_current_display_name_cli_passes_runtime_name_with_original_config(self):
        path = self.root / 'input.txt'
        path.write_text(source(), encoding='utf-8')
        with patch.object(batch, 'BatchStore'), patch.object(batch, 'run_batch', return_value=[batch.BatchResult(1, 'env1', 'completed')]) as run, redirect_stdout(io.StringIO()):
            self.assertEqual(batch.main(['--file', str(path), '--only-row', '1', '--workers', '1', '--group-id', '0',
                                         '--current-profile-name', 'Renamed Person']), 0)
        accounts, options = run.call_args.args
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].fingerprint, self.accounts[0].fingerprint)
        self.assertEqual(options.current_profile_name, 'Renamed Person')
        self.assertEqual(accounts[0].config['full_name'], 'First Family1')

    def test_current_display_name_webmail_uses_original_checkpoint_and_forwards_name(self):
        from account_creation import registration, webmail
        state = registration.RegistrationState('env1', self.root / 'registration')
        state.prepare(self.accounts[0].config)
        state.checkpoint('submitting')
        before = state.path.read_bytes()
        events = []
        @contextmanager
        def start_gate(base_url):
            events.append('gate-enter')
            yield
            events.append('gate-exit')
        with patch.object(webmail, 'RegistrationState', return_value=state), patch.object(state, 'prepare', wraps=state.prepare) as prepare, patch.object(webmail, 'Workflow') as workflow, patch.object(webmail, 'environment_lock'), patch.object(webmail.profiles, 'AdsPowerProfileClient') as client, patch.object(webmail, 'AvatarStore'), patch.object(webmail, 'CoverStore'), patch.object(webmail, 'allow_facebook_notifications'), patch.object(webmail, 'browser_start_slot', side_effect=start_gate), patch.object(webmail, 'sync_playwright') as playwright:
            browser = playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [MagicMock()]
            client.return_value.start_environment.side_effect = lambda env: events.append('start') or 'ws://127.0.0.1:1234/'
            playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.side_effect = lambda *args, **kwargs: events.append('connect') or browser
            result = webmail.login_webmail_in_environment('env1', self.accounts[0].config,
                submit_profile=True, current_profile_name='Renamed Person', stagger_start=True,
                on_window_opened=lambda: events.append('opened'))
            self.assertIs(result, workflow.return_value.run.return_value)
            prepare.assert_called_once_with(self.accounts[0].config, resume=True, require_submitted=True)
            self.assertEqual(workflow.call_args.kwargs['current_profile_name'], 'Renamed Person')
            self.assertEqual(workflow.call_args.args[2].first_name, 'First')
            client.return_value.start_environment.assert_called_once_with('env1')
            client.return_value.create_profile.assert_not_called()
        self.assertEqual(events, ['gate-enter', 'start', 'gate-exit', 'opened', 'connect'])
        self.assertEqual(state.path.read_bytes(), before)

    def test_current_display_name_webmail_missing_checkpoint_never_starts_browser(self):
        from account_creation import registration, webmail
        state = registration.RegistrationState('env1', self.root / 'missing-registration')
        with patch.object(webmail, 'RegistrationState', return_value=state), patch.object(webmail, 'environment_lock'), patch.object(webmail.profiles, 'AdsPowerProfileClient') as client, patch.object(webmail, 'sync_playwright') as playwright:
            with self.assertRaises(registration.RegistrationReviewRequired):
                webmail.login_webmail_in_environment('env1', self.accounts[0].config,
                    submit_profile=True, current_profile_name='Renamed Person')
            client.return_value.start_environment.assert_not_called()
            playwright.assert_not_called()
        self.assertFalse(state.path.exists())

    def test_review_subclass_keeps_fixed_reason_without_exception_text(self):
        from account_creation.workflow import CenterContentPending
        from account_creation.security_navigation import PasswordConfirmationReviewRequired
        class ExtraPasswordReview(PasswordConfirmationReviewRequired):
            pass
        from account_creation.totp_reauth import TotpReauthReviewRequired
        self.assertEqual(batch._safe_reason(CenterContentPending('fake-secret')), 'two_factor')
        self.assertEqual(batch._safe_reason(ExtraPasswordReview('fake-secret')), 'password')
        self.assertEqual(batch._safe_reason(TotpReauthReviewRequired('fake-secret')), 'reauth')
        self.assertEqual(batch._safe_reason(ValueError('fake-secret')), 'internal')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = BatchStore(self.root / 'batch/tasks.sqlite3')
        self.options = batch.BatchOptions()
        self.accounts = batch.parse_accounts(source(), options=self.options)
        self.client = MagicMock()
        self.client.create_profile.side_effect = [SimpleNamespace(environment_id=f'env{i}') for i in range(1, 20)]
        self.precheck = patch.object(batch, '_precheck_images')
        self.reserve = patch.object(batch, '_reserve_images')
        self.check_mock = self.precheck.start()
        self.reserve_mock = self.reserve.start()
        self.addCleanup(self.precheck.stop)
        self.addCleanup(self.reserve.stop)

    def prepare(self, account=None):
        return batch.prepare_account(account or self.accounts[0], self.options, self.store, self.client)

    def execute(self, account=None, token=None, login=fake_success, client=None):
        account = account or self.accounts[0]
        token = token or self.prepare(account)
        return batch.execute_account(account, self.options, self.store.database, token,
                                     login=login, client=client or self.client)

    def test_parser_and_validation_do_not_modify_global_configuration(self):
        with patch.object(batch.profiles, 'PROFILE_CONFIG', {'sentinel': True}):
            rows = batch.parse_accounts(source(55), group_id='12')
            self.assertEqual(len(rows), 55)
            self.assertEqual(rows[0].config['group_id'], '12')
            self.assertEqual(batch.profiles.PROFILE_CONFIG, {'sentinel': True})
            self.assertEqual(rows[0].config['full_name'], 'First Family1')
            self.assertEqual(rows[0].config['proxy']['port'], 1080)
            self.assertNotIn('mail-pass', repr(rows))

    def test_invalid_or_duplicate_input_rejects_whole_file_without_echo(self):
        for text in (source(1) + '\n' + source(1).upper(), source(1) + '\ninvalid-secret',
                     source(1).replace(':1080:', ':65536:'), source(1).replace(':1080:', ':x:'),
                     source(1).replace('mail-pass-1', 'bad|password'), ''):
            with self.subTest(text_length=len(text)):
                with self.assertRaises(batch.BatchInputError) as caught:
                    batch.parse_accounts(text)
                self.assertNotIn('secret', str(caught.exception))
                self.assertNotIn('person1', str(caught.exception))

    def test_blank_lines_use_original_line_numbers_and_reorder_keeps_identity(self):
        rows = batch.parse_accounts('\n' + source(1) + '\n\n')
        self.assertEqual(rows[0].row, 2)
        self.assertEqual(rows[0].account, self.accounts[0].account)
        self.assertEqual(rows[0].fingerprint, self.accounts[0].fingerprint)
        self.assertNotEqual(batch.parse_accounts(source(1), group_id='7')[0].fingerprint, rows[0].fingerprint)

    def test_check_only_never_initializes_store_or_calls_api_or_images(self):
        path = self.root / 'input.txt'
        path.write_text(source(55), encoding='utf-8-sig')
        with patch.object(batch, 'BatchStore') as store, patch.object(batch, 'BatchClient') as client:
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(batch.main(['--file', str(path), '--check-only', '--group-id', '0']), 0)
            self.assertIn('55', output.getvalue())
            self.assertNotIn('mail-pass', output.getvalue())
            store.assert_not_called()
            client.assert_not_called()
        self.reserve_mock.assert_not_called()
        self.check_mock.assert_not_called()

    def test_persist_creating_before_request_and_id_before_image_reservation(self):
        account = self.accounts[0]
        def create(spec):
            self.assertEqual(self.store.get(account.account)['creation'], 'creating')
            return SimpleNamespace(environment_id='env1')
        def reserve(environment, options):
            row = self.store.get(account.account)
            self.assertEqual(row['environment'], environment)
            self.assertEqual(row['creation'], 'ready')
        self.client.create_profile.side_effect = create
        self.reserve_mock.side_effect = reserve
        token = self.prepare()
        self.assertEqual(len(token), 32)
        self.assertEqual(self.store.get(account.account)['images_ready'], 1)

    def test_creation_timeout_and_restart_do_not_create_again(self):
        self.client.create_profile.side_effect = ProfileCreationUncertain('fake secret')
        self.assertEqual(self.prepare().reason, 'creation_uncertain')
        self.assertEqual(self.prepare().reason, 'creation_uncertain')
        self.client.create_profile.assert_called_once()
        self.reserve_mock.assert_not_called()

    def test_crash_after_creating_before_response_blocks_creation(self):
        account = self.accounts[0]
        self.store.register(account.account, account.fingerprint)
        self.store.update(account.account, account.fingerprint, creation='creating')
        self.assertEqual(self.prepare().outcome, 'review')
        self.client.create_profile.assert_not_called()

    def test_definite_rejection_can_retry_without_new_id_on_same_invocation(self):
        self.client.create_profile.side_effect = [ProfileCreationError('rejected'), SimpleNamespace(environment_id='env1')]
        self.assertEqual(self.prepare().reason, 'creation_rejected')
        self.assertEqual(self.client.create_profile.call_count, 1)
        self.assertIsInstance(self.prepare(), str)
        self.assertEqual(self.client.create_profile.call_count, 2)

    def test_cannot_persist_environment_response_no_second_creation(self):
        real = self.store.update
        def failing(account, fingerprint, **changes):
            if changes.get('creation') == 'ready':
                raise BatchStateError('disk error')
            return real(account, fingerprint, **changes)
        with patch.object(self.store, 'update', side_effect=failing):
            self.assertEqual(self.prepare().reason, 'creation_uncertain')
        self.assertEqual(self.prepare().reason, 'creation_uncertain')
        self.client.create_profile.assert_called_once()

    def test_image_precheck_failure_prevents_creation(self):
        self.check_mock.side_effect = RuntimeError('fake image failure')
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.client.create_profile.assert_not_called()

    def test_failure_after_id_saved_reuses_id_and_original_images_on_restart(self):
        self.reserve_mock.side_effect = [RuntimeError('fake image failure'), None]
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertEqual(self.store.get(self.accounts[0].account)['environment'], 'env1')
        self.prepare()
        self.prepare()
        self.client.create_profile.assert_called_once()
        self.assertEqual(self.reserve_mock.call_count, 2)
        self.assertEqual(self.reserve_mock.call_args_list[0].args[0], self.reserve_mock.call_args_list[1].args[0])

    def test_configuration_change_is_review_without_duplicate_creation(self):
        self.prepare()
        changed = batch.parse_accounts(source().replace('mail-pass-1', 'changed-pass'))[0]
        with self.assertRaises(BatchStateError):
            self.prepare(changed)
        self.client.create_profile.assert_called_once()

    def test_metadata_contains_no_credentials_or_names(self):
        self.prepare()
        raw = self.store.database.read_bytes()
        for value in ('person1@example.test', 'mail-pass-1', 'First Family1', 'proxy-pass', '192.0.2.1'):
            self.assertNotIn(value.encode(), raw)

    def test_browser_control_diagnostic_survives_batch_storage_without_raw_exception(self):
        from account_creation.webmail import BrowserConnectionError
        from account_creation.api_diagnostics import attach_diagnostic, ApiDiagnostic
        def fail_connection(*args):
            raise attach_diagnostic(BrowserConnectionError('fake-private-control-address'),
                                    'browser_connect', 'cdp_initialize_timeout')
        result = self.execute(login=fail_connection)
        self.assertEqual(result.reason, 'browser_control')
        row = self.store.get(self.accounts[0].account)
        self.assertEqual(ApiDiagnostic.decode(row['diagnostic']).reason, 'cdp_initialize_timeout')
        output = io.StringIO()
        with redirect_stdout(output):
            batch.print_result(result)
        self.assertIn('标签页初始化超时', output.getvalue())
        self.assertNotIn('fake-private', output.getvalue())
        self.assertNotIn(b'fake-private', self.store.database.read_bytes())
        self.client.close_completed.assert_not_called()

    def test_failure_history_preserves_each_attempt_after_later_success(self):
        from account_creation.api_diagnostics import attach_diagnostic
        from account_creation.registration import RegistrationReviewRequired
        def fail(*args):
            raise attach_diagnostic(RegistrationReviewRequired('private-password-and-page-text'),
                                    'remember_locate', 'ui_obscured')
        self.execute(login=fail)
        self.execute(login=fail)
        files = list((self.store.database.parent/'failures').glob('*.jsonl'))
        self.assertEqual(len(files), 1)
        history = files[0].read_text(encoding='utf-8')
        self.assertEqual(len(history.splitlines()), 2)
        self.assertIn('remember_locate', history)
        self.assertNotIn('private', history)
        self.assertEqual(self.execute().outcome, 'completed')
        self.assertEqual(files[0].read_text(encoding='utf-8'), history)
        self.assertEqual(self.store.get(self.accounts[0].account)['diagnostic'], '')

    def test_missing_or_corrupt_registry_never_reinitializes(self):
        self.prepare()
        self.store.database.unlink()
        with self.assertRaises(BatchStateError):
            self.prepare()
        self.store.database.write_bytes(b'not-a-database')
        with self.assertRaises(BatchStateError):
            self.prepare()
        self.client.create_profile.assert_called_once()

    def test_completion_is_saved_before_close_and_rerun_skips_everything(self):
        def close(environment):
            self.assertEqual(self.store.get(self.accounts[0].account)['outcome'], 'completed')
        self.client.close_completed.side_effect = close
        result = self.execute()
        self.assertEqual(result.outcome, 'completed')
        self.assertIsInstance(self.prepare(), batch.BatchResult)
        self.client.close_completed.assert_called_once_with('env1')
        self.client.create_profile.assert_called_once()
        self.reserve_mock.assert_called_once()

    def test_required_public_page_must_be_verified_before_close(self):
        def incomplete(environment, config, options):
            return SimpleNamespace(environment_id=environment, facebook_home_status='opened',
                page_creation_required=True, page_creation_status=None, page_id=None, completed_on=None)
        result = self.execute(login=incomplete)
        self.assertEqual(result.outcome, 'failed')
        self.client.close_completed.assert_not_called()
        self.assertNotEqual(self.store.get(self.accounts[0].account)['outcome'], 'completed')

    def test_public_page_failure_has_own_reason_and_never_closes(self):
        from account_creation.page_creation import PageCreationReviewRequired

        def fail(*args):
            raise PageCreationReviewRequired('公共主页结果待核查')
        result = self.execute(login=fail)
        self.assertEqual((result.outcome, result.reason), ('failed', 'page_creation'))
        self.client.close_completed.assert_not_called()

    def test_verified_public_page_date_saved_before_close(self):
        def success(environment, config, options):
            return SimpleNamespace(environment_id=environment, facebook_home_status='opened',
                page_creation_required=True, page_creation_status='verified', page_id='700000000000001',
                completed_on='2026-10-22')

        def close(environment):
            self.assertEqual(self.store.get(self.accounts[0].account)['completed_on'], '2026-10-22')
        self.client.close_completed.side_effect = close
        self.assertEqual(self.execute(login=success).outcome, 'completed')

    def test_explicit_page_refusal_completes_and_survives_close_retry(self):
        def refusal(environment, config, options):
            return SimpleNamespace(environment_id=environment, facebook_home_status='opened',
                page_creation_required=True, page_creation_status='unavailable', page_id=None,
                page_creation_restriction='account_too_new', completed_on='2026-10-22')
        self.client.close_completed.side_effect = [OSError('offline close failure'), None]
        result = self.execute(login=refusal)
        self.assertEqual((result.outcome, result.page_creation_result), ('close_pending', '无法创建主页'))
        result = self.execute(login=MagicMock(side_effect=AssertionError('No business retry')))
        self.assertEqual((result.outcome, result.page_creation_result, result.completed_on),
                         ('completed', '无法创建主页', '2026-10-22'))
        prepared = batch.prepare_account(self.accounts[0], self.options, self.store, self.client)
        self.assertEqual(prepared.page_creation_result, '无法创建主页')
        account = self.accounts[0]
        with self.assertRaises(BatchStateError):
            self.store.update(account.account, account.fingerprint, page_creation_result='')

    def test_submit_exhaustion_uses_existing_number_date_page_result_and_close_retry(self):
        def unavailable(environment, config, options):
            return SimpleNamespace(environment_id=environment,facebook_home_status='opened',
                page_creation_required=True,page_creation_status='unavailable',page_id=None,
                page_creation_restriction='step1_unconfirmed_after_retries',completed_on='2026-10-22')
        self.client.close_completed.side_effect=[OSError('fixture'),None]
        result=self.execute(login=unavailable)
        self.assertEqual((result.outcome,result.page_creation_result,result.completed_on),
                         ('close_pending','无法创建主页','2026-10-22'))
        result=self.execute(login=MagicMock(side_effect=AssertionError('No business replay')))
        self.assertEqual((result.outcome,result.page_creation_result),('completed','无法创建主页'))

    def test_final_submit_context_spans_only_one_retry_run(self):
        from account_creation.page_submit_fallback import _FINAL_ATTEMPT
        contexts=[]
        def execute(*args,**kwargs):
            current=_FINAL_ATTEMPT.get()
            contexts.append((current['last'],current['budget']))
            return batch.BatchResult(1,'env1','failed','page_creation')
        with patch.object(batch,'execute_account',side_effect=execute), \
                patch.object(batch.time,'sleep') as pause,redirect_stdout(io.StringIO()):
            batch.execute_with_retries(self.accounts[0],self.options,self.store.database,'fake-token')
        self.assertEqual([last for last,_ in contexts],[False,False,False,True])
        self.assertTrue(all(budget is contexts[0][1] for _,budget in contexts))
        self.assertEqual([call.args[0] for call in pause.call_args_list],[15,15,15])
        self.assertIsNone(_FINAL_ATTEMPT.get())

    def test_unknown_page_failure_cannot_claim_refusal_completion(self):
        def invalid(environment, config, options):
            return SimpleNamespace(environment_id=environment, facebook_home_status='opened',
                page_creation_required=True, page_creation_status='unavailable', page_id=None,
                page_creation_restriction='network_error', completed_on='2026-10-22')
        self.assertEqual(self.execute(login=invalid).outcome, 'failed')
        self.client.close_completed.assert_not_called()

    def test_close_failure_rerun_only_closes_even_if_local_images_gone(self):
        self.client.close_completed.side_effect = [OSError('fake close failure'), None]
        self.assertEqual(self.execute().outcome, 'close_pending')
        self.reserve_mock.side_effect = RuntimeError('images no longer present')
        login = MagicMock(side_effect=AssertionError('must not register again'))
        self.assertEqual(self.execute(login=login).outcome, 'completed')
        login.assert_not_called()
        self.assertEqual(self.client.close_completed.call_count, 2)
        self.client.create_profile.assert_called_once()

    def test_failure_retains_environment_and_resume_uses_same_id(self):
        login = MagicMock(side_effect=ValueError('fake-secret-never-log'))
        result = self.execute(login=login)
        self.assertEqual(result.outcome, 'failed')
        self.assertNotIn('fake-secret', repr(result))
        self.client.close_completed.assert_not_called()
        self.assertEqual(self.execute().environment, result.environment)
        self.client.create_profile.assert_called_once()

    def test_automatic_retries_wait_ten_seconds_and_resume_same_task_up_to_three_times(self):
        from account_creation.api_diagnostics import ApiDiagnostic, attach_diagnostic
        from account_creation.settings_navigation import SettingsNavigationReviewRequired
        account = self.accounts[0]
        token = self.prepare()
        calls, pauses = [], []
        marker = self.root / 'original-checkpoint.txt'
        marker.write_text('already-completed-steps', encoding='utf-8')
        def login(environment, config, options, **kwargs):
            calls.append(environment)
            self.assertEqual(marker.read_text(encoding='utf-8'), 'already-completed-steps')
            self.assertEqual(self.store.get(account.account)['token'], token)
            raise attach_diagnostic(SettingsNavigationReviewRequired('fake-private-failure'),
                                    'totp_stage', 'account_mismatch')
        def pause(seconds):
            pauses.append(seconds)
            # 已结束原尝试，等待期间不占账号或旧容量槽。
            with environment_lock(account.account, self.store.locks), environment_lock('batch-worker-slot-0', self.store.locks):
                self.assertEqual(self.store.get(account.account)['outcome'], 'failed')
        with patch.object(batch, '_login', side_effect=login), patch.object(batch.time, 'sleep', side_effect=pause), redirect_stdout(io.StringIO()) as output:
            result = batch.execute_with_retries(account, self.options, self.store.database, token)
        self.assertEqual(calls, ['env1'] * 4)
        self.assertEqual(pauses, [15] * 3)
        self.assertEqual(result.outcome, 'failed')
        self.assertEqual(self.store.get(account.account)['diagnostic'], result.diagnostic)
        self.assertEqual(ApiDiagnostic.decode(result.diagnostic).reason, 'account_mismatch')
        for number in range(1, 4):
            self.assertIn(f'自动重试 {number}/3', output.getvalue())
        self.assertIn('已达自动重试3次上限', output.getvalue())
        self.assertNotIn('fake-private', output.getvalue())
        self.client.create_profile.assert_called_once()
        self.reserve_mock.assert_called_once()
        self.client.close_completed.assert_not_called()

    def test_automatic_retry_stops_on_success_and_closes_once(self):
        token = self.prepare()
        replies = [ValueError('fake private'), SimpleNamespace(environment_id='env1', facebook_home_status='opened')]
        with patch.object(batch, '_login', side_effect=replies) as login, patch.object(batch.time, 'sleep') as pause, \
                patch.object(batch, 'BatchClient', return_value=self.client), redirect_stdout(io.StringIO()):
            result = batch.execute_with_retries(self.accounts[0], self.options, self.store.database, token)
        self.assertEqual(result.outcome, 'completed')
        self.assertEqual(login.call_count, 2)
        pause.assert_called_once_with(15)
        self.client.close_completed.assert_called_once_with('env1')
        self.client.create_profile.assert_called_once()

    def test_automatic_close_retry_skips_completed_business(self):
        token = self.prepare()
        self.client.close_completed.side_effect = [OSError('lost close response'), None]
        with patch.object(batch, '_login', return_value=SimpleNamespace(environment_id='env1', facebook_home_status='opened')) as login, \
                patch.object(batch.time, 'sleep') as pause, patch.object(batch, 'BatchClient', return_value=self.client), redirect_stdout(io.StringIO()):
            result = batch.execute_with_retries(self.accounts[0], self.options, self.store.database, token)
        self.assertEqual(result.outcome, 'completed')
        login.assert_called_once()
        self.assertEqual(self.client.close_completed.call_count, 2)
        pause.assert_called_once_with(15)

    def test_retry_wait_new_token_supersedes_old_task_without_another_login(self):
        token = self.prepare()
        def pause(seconds):
            with environment_lock(self.accounts[0].account, self.store.locks):
                self.store.update(self.accounts[0].account, self.accounts[0].fingerprint, token='1' * 32)
        with patch.object(batch, '_login', side_effect=ValueError('fake failure')) as login, \
                patch.object(batch.time, 'sleep', side_effect=pause), redirect_stdout(io.StringIO()):
            result = batch.execute_with_retries(self.accounts[0], self.options, self.store.database, token)
        self.assertEqual(result.reason, 'superseded')
        login.assert_called_once()

    def test_review_invalid_state_and_success_do_not_start_automatic_retries(self):
        for outcome, reason in [('review', 'state'), ('review', 'superseded'), ('review', 'worker_interrupted'),
                                ('review', 'busy'), ('failed', 'state'), ('completed', '')]:
            expected = batch.BatchResult(1, 'env1', outcome, reason)
            with self.subTest(outcome=outcome, reason=reason), patch.object(batch, 'execute_account', return_value=expected) as execute, \
                    patch.object(batch.time, 'sleep') as pause:
                self.assertIs(batch.execute_with_retries(self.accounts[0], self.options, self.store.database, '0' * 32), expected)
                execute.assert_called_once()
                pause.assert_not_called()

    def test_window_notice_only_once_even_when_retries_reopen_same_environment(self):
        connection = MagicMock()
        opened = batch._WindowOpened(connection)
        opened()
        opened.attempt_failed()
        opened()
        connection.send.assert_called_once()
        self.assertIs(type(connection.send.call_args.args[0]), float)
        connection.reset_mock()
        before_open_failure = batch._WindowOpened(connection)
        before_open_failure.attempt_failed()
        before_open_failure()
        before_open_failure.attempt_failed()
        connection.send.assert_called_once_with(None)

    def test_retry_before_first_open_does_not_block_next_task(self):
        next_started = threading.Event()
        first_calls = []
        def login(environment, config, options, *, on_window_opened=None):
            if environment == 'env1':
                first_calls.append(True)
                if len(first_calls) == 1:
                    raise ValueError('failure before open')
                self.assertTrue(next_started.is_set())
            else:
                next_started.set()
            on_window_opened()
            return SimpleNamespace(environment_id=environment, facebook_home_status='opened')
        def pause(seconds):
            self.assertEqual(seconds, 15)
            self.assertTrue(next_started.wait(5), 'next task was blocked by failed first window')
        with patch.object(batch, '_login', side_effect=login), patch.object(batch.time, 'sleep', side_effect=pause), \
                patch.object(batch, 'BatchClient', return_value=FakeCloser()), patch.object(batch, 'BROWSER_START_INTERVAL', .01), \
                redirect_stdout(io.StringIO()):
            results = batch.run_batch(self.accounts[:2], self.options, store=self.store, client=self.client,
                                      executor_factory=lambda: ThreadPoolExecutor(2))
        self.assertEqual([r.outcome for r in results], ['completed', 'completed'])
        self.assertEqual(len(first_calls), 2)
        self.assertEqual(self.client.create_profile.call_count, 2)

    def test_spawn_retry_budget_is_independent_per_row_and_results_count_once(self):
        self.store.register(self.accounts[0].account, self.accounts[0].fingerprint)
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('CREATE TABLE retry_events(account_row INTEGER,phase TEXT,value INTEGER)')
        reported = []
        with patch.object(batch, 'BROWSER_START_INTERVAL', .01):
            results = batch.run_batch(self.accounts[:2], self.options, store=self.store, client=self.client,
                                      worker=retry_spawn_worker, report=reported.append)
        self.assertEqual([r.outcome for r in results], ['completed', 'failed'])
        self.assertEqual(len(reported), 2)
        with closing(sqlite3.connect(self.store.database)) as db:
            for row in (1, 2):
                events = db.execute('SELECT phase,value FROM retry_events WHERE account_row=? ORDER BY rowid',(row,)).fetchall()
                self.assertEqual([value for phase, value in events if phase == 'attempt'], [1, 2, 3, 4])
                self.assertEqual([value for phase, value in events if phase == 'wait'], [15, 15, 15])
        self.assertEqual(self.client.create_profile.call_count, 2)
        self.assertEqual(self.reserve_mock.call_count, 2)

    def test_unknown_creation_is_not_automatically_retried(self):
        self.client.create_profile.side_effect = ProfileCreationUncertain('fake-private')
        with patch.object(batch, 'execute_with_retries') as execute, patch.object(batch.time, 'sleep') as pause:
            results = batch.run_batch(self.accounts[:1], self.options, store=self.store, client=self.client, worker=execute)
        self.assertEqual(results[0].reason, 'creation_uncertain')
        execute.assert_not_called()
        pause.assert_not_called()
        self.client.create_profile.assert_called_once()

    def test_old_queued_worker_cannot_run_after_new_preparation(self):
        old_token = self.prepare()
        self.prepare()
        login = MagicMock()
        self.assertEqual(self.execute(token=old_token, login=login).reason, 'superseded')
        login.assert_not_called()
        self.client.close_completed.assert_not_called()

    def test_active_account_and_coordinator_locks_prevent_duplicate_execution(self):
        self.prepare()
        with environment_lock(self.accounts[0].account, self.store.locks):
            with self.assertRaises(EnvironmentInUse):
                self.prepare()
            self.assertEqual(self.execute(token='0' * 32).reason, 'busy')
        with environment_lock('account-creation-batch-coordinator', self.store.locks):
            with self.assertRaises(EnvironmentInUse):
                batch.run_batch(self.accounts, self.options, store=self.store, client=self.client)

    def test_orphan_worker_slots_prevent_exceeding_same_concurrency_on_restart(self):
        token = self.prepare()
        login = MagicMock()
        with environment_lock('batch-worker-slot-0', self.store.locks), environment_lock('batch-worker-slot-1', self.store.locks):
            self.assertEqual(self.execute(token=token, login=login).reason, 'busy')
        login.assert_not_called()
        self.assertEqual(self.execute().outcome, 'completed')

    def test_login_adapter_passes_per_row_configuration_to_existing_resume_workflow(self):
        opened = MagicMock()
        with patch('account_creation.webmail.login_webmail_in_environment') as login:
            batch._login('env1', self.accounts[0].config, self.options, on_window_opened=opened)
        self.assertEqual(login.call_args.args, ('env1', self.accounts[0].config))
        self.assertTrue(login.call_args.kwargs['submit_profile'])
        self.assertTrue(login.call_args.kwargs['stagger_start'])
        self.assertIs(login.call_args.kwargs['on_window_opened'], opened)
        opened.assert_not_called()

    def test_browser_start_gate_failure_prevents_actual_start_and_connection(self):
        from account_creation import webmail, api_rate_limit
        from account_creation.api_diagnostics import ApiDiagnostic
        error = api_rate_limit.ApiRateLimitError(diagnostic=ApiDiagnostic('browser_start_gate', 'gate_timeout'))
        opened = MagicMock()
        with patch.object(webmail, 'environment_lock'), patch.object(webmail.profiles, 'AdsPowerProfileClient') as client, patch.object(webmail, 'browser_start_slot', side_effect=error), patch.object(webmail, 'sync_playwright') as playwright:
            with self.assertRaises(api_rate_limit.ApiRateLimitError):
                webmail.login_webmail_in_environment('env1', self.accounts[0].config, stagger_start=True,
                                                     on_window_opened=opened)
            client.return_value.start_environment.assert_not_called()
            playwright.assert_not_called()
        opened.assert_not_called()

    def test_start_failure_never_notifies_window_opened_or_connects(self):
        from account_creation import webmail
        opened = MagicMock()
        with patch.object(webmail, 'environment_lock'), patch.object(webmail.profiles, 'AdsPowerProfileClient') as client, patch.object(webmail, 'sync_playwright') as playwright:
            client.return_value.start_environment.side_effect = RuntimeError('fake start failure')
            with self.assertRaises(RuntimeError):
                webmail.login_webmail_in_environment('env1', self.accounts[0].config, on_window_opened=opened)
            client.return_value.start_environment.assert_called_once_with('env1')
            playwright.assert_not_called()
        opened.assert_not_called()

    def test_binding_requires_uncertain_creation_exact_remark_and_unique_id(self):
        for account in self.accounts[:2]:
            self.store.register(account.account, account.fingerprint)
            self.store.update(account.account, account.fingerprint, creation='creating')
        self.client.get_remark.return_value = 'wrong@example.test|wrong'
        with self.assertRaises(BatchStateError):
            batch.bind_environment(self.accounts[0], self.options, self.store, 'env1', self.client)
        self.client.get_remark.return_value = 'person1@example.test|mail-pass-1|FAKEKEY|'
        batch.bind_environment(self.accounts[0], self.options, self.store, 'env1', self.client)
        self.client.get_remark.return_value = 'person2@example.test|mail-pass-2'
        with self.assertRaises(BatchStateError):
            batch.bind_environment(self.accounts[1], self.options, self.store, 'env1', self.client)
        self.client.create_profile.assert_not_called()

    def test_completed_state_and_environment_cannot_be_reset(self):
        self.execute()
        account = self.accounts[0]
        for changes in ({'outcome': 'pending'}, {'environment': 'env2'}, {'creation': 'pending'},
                        {'close_state': 'pending'}, {'images_ready': 0}):
            with self.subTest(changes=changes), self.assertRaises(BatchStateError):
                self.store.update(account.account, account.fingerprint, **changes)

    def test_scheduler_isolates_config_and_preparation_failures(self):
        self.prepare()
        changed = batch.parse_accounts(source().replace('mail-pass-1', 'changed-pass'))
        def worker(account, options, database, token, workers, **kwargs):
            return batch.execute_account(account, options, database, token, workers, login=fake_success, client=FakeCloser())
        with ThreadPoolExecutor(2) as executor:
            result = batch.run_batch(changed, self.options, store=self.store, client=self.client,
                                     executor_factory=lambda: executor, worker=worker)
        self.assertEqual([item.outcome for item in result], ['review', 'completed', 'completed'])

    def test_preparation_failure_does_not_block_other_accounts(self):
        self.reserve_mock.side_effect = [RuntimeError('fake failure'), None, None]
        def worker(account, options, database, token, workers, **kwargs):
            return batch.execute_account(account, options, database, token, workers, login=fake_success, client=FakeCloser())
        with ThreadPoolExecutor(2) as executor:
            result = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                     executor_factory=lambda: executor, worker=worker)
        self.assertEqual([item.outcome for item in result], ['review', 'completed', 'completed'])
        first = self.store.get(self.accounts[0].account)
        self.assertEqual((first['environment'], first['outcome']), ('env1', 'failed'))

    def test_broken_process_pool_does_not_create_environments_for_all_remaining_rows(self):
        class BrokenExecutor:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def submit(self, *args):
                raise BrokenProcessPool('fake process died')
        result = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                 executor_factory=BrokenExecutor)
        self.assertTrue(all(item.outcome == 'review' for item in result))
        self.assertTrue(all(item.reason == 'worker_interrupted' for item in result))
        self.client.create_profile.assert_called_once()
        self.assertIsNone(self.store.get(self.accounts[1].account))

    def test_lost_worker_result_after_durable_completion_never_repeats_business(self):
        token = self.prepare()
        self.assertEqual(self.execute(token=token).outcome, 'completed')
        login = MagicMock(side_effect=AssertionError('duplicate business'))
        result = self.execute(token=token, login=login)
        self.assertEqual(result.outcome, 'completed')
        login.assert_not_called()
        self.client.close_completed.assert_called_once()

    def test_real_spawn_two_processes_isolation_order_and_resume(self):
        self.store.register(self.accounts[0].account, self.accounts[0].fingerprint)
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('CREATE TABLE events(account_row INTEGER, phase TEXT)')
        factory = lambda: ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context('spawn'))
        results = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                  workers=2, executor_factory=factory, worker=spawn_worker)
        self.assertEqual([item.outcome for item in results], ['completed', 'failed', 'completed'])
        self.assertEqual([call.args[0] for call in self.reserve_mock.call_args_list], ['env1', 'env2', 'env3'])
        with closing(sqlite3.connect(self.store.database)) as db:
            events = db.execute('SELECT phase FROM events ORDER BY rowid').fetchall()
        active, peak = 0, 0
        for (phase,) in events:
            active += 1 if phase == 'start' else -1
            peak = max(peak, active)
        self.assertEqual(peak, 2)
        self.assertEqual(active, 0)
        results = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                  workers=2, executor_factory=factory, worker=spawn_worker)
        self.assertEqual([item.outcome for item in results], ['completed', 'failed', 'completed'])
        self.assertEqual(self.client.create_profile.call_count, 3)
        with closing(sqlite3.connect(self.store.database)) as db:
            rows = db.execute('SELECT account_row FROM events ORDER BY rowid').fetchall()
        self.assertEqual([row[0] for row in rows[-2:]], [2, 2])

    def test_default_real_spawn_launches_after_open_delay_without_waiting_for_completion(self):
        self.store.register(self.accounts[0].account, self.accounts[0].fingerprint)
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('CREATE TABLE launch_events(account_row INTEGER, phase TEXT, at REAL)')
        prepared_at = {}
        def announce(row, environment):
            prepared_at[row] = time.monotonic()
        self.assertEqual(batch.BROWSER_START_INTERVAL, 15)
        with patch.object(batch, 'BROWSER_START_INTERVAL', .15):
            results = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                      worker=cadence_worker, announce=announce)
        self.assertEqual([item.outcome for item in results], ['completed', 'failed', 'completed'])
        with closing(sqlite3.connect(self.store.database)) as db:
            events = db.execute('SELECT account_row,phase,at FROM launch_events ORDER BY rowid').fetchall()
        timings = {(row, phase): at for row, phase, at in events}
        self.assertEqual([row for row, phase, at in events if phase == 'opened'], [1, 2, 3])
        for row in (2, 3):
            self.assertGreaterEqual(prepared_at[row] - timings[row - 1, 'opened'], .15)
            self.assertLess(timings[row, 'opened'], timings[1, 'end'])
        self.assertLess(timings[2, 'end'], prepared_at[3])
        self.assertEqual(self.client.create_profile.call_count, 3)

    def simulate_group_dispatch(self, *, workers=None, count=11):
        from concurrent.futures import Future
        accounts = batch.parse_accounts(source(count))
        clock = [1000.0]
        starts, running, pauses, prepared = [], [], [], []
        peak = [0]
        self_test = self

        class Executor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def submit(self, *args):
                if workers is None:
                    wrapper, worker, account, options, database, token, sender = args
                    self_test.assertIs(wrapper, batch._cadenced_worker)
                    sender.send(clock[0])
                else:
                    worker, account, options, database, token, limit = args
                    self_test.assertEqual(limit, workers)
                self_test.assertIs(worker, batch.execute_with_retries)
                future = Future()
                starts.append((account.row, clock[0]))
                # The first row stays busy longest (including its retry waits).
                duration = 180 if (account.row - 1) % 3 == 0 else 100
                running.append((future, account, clock[0] + duration))
                peak[0] = max(peak[0], sum(not f.done() for f, _, _ in running))
                return future

        def advance(pending, **kwargs):
            clock[0] += .5
            for future, account, end in running:
                if not future.done() and clock[0] >= end:
                    outcome = 'failed' if account.row % 3 == 2 else 'completed'
                    future.set_result(batch.BatchResult(account.row, f'env{account.row}', outcome))

        def pause(seconds):
            self.assertEqual(seconds, 10)
            self.assertTrue(all(f.done() for f, _, _ in running))
            pauses.append(clock[0])
            clock[0] += seconds

        def prepare(account, *args):
            prepared.append((account.row, clock[0]))
            return 'fake-token'

        with patch.object(batch, 'prepare_account', side_effect=prepare), \
                patch.object(batch.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(batch.time, 'sleep', side_effect=pause), \
                patch.object(batch, 'wait', side_effect=advance):
            results = batch.run_batch(accounts, self.options, workers=workers, store=self.store, client=self.client,
                                      executor_factory=Executor)
        self.assertEqual(batch.MAX_ACTIVE_TASKS, 3)
        self.assertEqual(batch.BATCH_PAUSE_SECONDS, 10)
        self.assertEqual(peak[0], 3 if workers is None else workers)
        self.assertEqual(starts, prepared)
        self.assertEqual([r.row for r in results], list(range(1, count+1)))
        self.assertEqual(len(pauses), (count-1)//3)
        for first in range(4, count+1, 3):
            previous = [end for _, account, end in running if first-3 <= account.row < first]
            self.assertEqual(dict(starts)[first], max(previous)+10)
        return starts

    def test_three_task_groups_wait_for_all_final_results_and_ten_second_pause(self):
        starts = self.simulate_group_dispatch()
        self.assertEqual(starts, [(1,1000.0),(2,1015.0),(3,1030.0),(4,1190.0),
                                 (5,1205.0),(6,1220.0),(7,1380.0),(8,1395.0),
                                 (9,1410.0),(10,1570.0),(11,1585.0)])

    def test_explicit_lower_capacity_cannot_bypass_group_barrier(self):
        self.simulate_group_dispatch(workers=2)

    def test_preparation_only_results_count_towards_groups_without_final_pause(self):
        accounts = batch.parse_accounts(source(7))
        events = []
        def prepare(account, *args):
            events.append(account.row)
            return batch.BatchResult(account.row, None, 'review', 'creation_uncertain')
        with patch.object(batch, 'prepare_account', side_effect=prepare), \
                patch.object(batch.time, 'sleep', side_effect=lambda seconds: events.append(('pause',seconds))), \
                patch.object(batch, '_TaskProcessExecutor') as factory:
            results = batch.run_batch(accounts, self.options, store=self.store, client=self.client)
        self.assertEqual(events, [1,2,3,('pause',10),4,5,6,('pause',10),7])
        factory.return_value.__enter__.return_value.submit.assert_not_called()
        self.assertEqual(len(results),7)

    def test_explicit_workers_cannot_exceed_three_before_preparation(self):
        for workers in (4, 5, 6, 7):
            with self.subTest(workers=workers), patch.object(batch, 'prepare_account') as prepare:
                with self.assertRaises(batch.BatchInputError):
                    batch.run_batch(self.accounts, self.options, workers=workers,
                                    store=self.store, client=self.client)
                prepare.assert_not_called()
            with patch.object(batch, 'read_accounts') as read, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    batch.main(['--file', 'unused.txt', '--workers', str(workers)])
                read.assert_not_called()

    def test_cli_defaults_to_three_task_groups(self):
        path = self.root / 'input.txt'
        path.write_text(source(), encoding='utf-8')
        with patch.object(batch, 'BatchStore'), patch.object(batch, 'run_batch', return_value=[]) as run, redirect_stdout(io.StringIO()) as output:
            batch.main(['--file', str(path), '--rows', '1', '2', '3', '--group-id', '0'])
        self.assertIsNone(run.call_args.kwargs['workers'])
        self.assertIn('同时执行上限 3', output.getvalue())
        self.assertIn('每批最多3项，全部结束后等待10秒', output.getvalue())

    def test_default_process_death_and_failure_before_open_do_not_block_remaining_tasks(self):
        started = time.monotonic()
        results = batch.run_batch(self.accounts, self.options, store=self.store, client=self.client,
                                  worker=interrupted_worker)
        self.assertEqual([item.outcome for item in results], ['review', 'failed', 'completed'])
        self.assertEqual(results[0].reason, 'worker_interrupted')
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(self.client.create_profile.call_count, 3)

    def test_empty_batch_never_opens_executor_or_creates_records(self):
        factory = MagicMock()
        self.assertEqual(batch.run_batch([], self.options, executor_factory=factory), [])
        factory.assert_not_called()


class CloseApiTests(unittest.TestCase):
    def setUp(self):
        self.client = batch.BatchClient('http://127.0.0.1:50325', api_key='fake-key')
        self.lock = patch.object(batch, 'environment_lock')
        self.lock.start()
        self.addCleanup(self.lock.stop)

    def test_active_stop_and_confirm_exact_id_only(self):
        with patch.object(self.client, '_remark_request', side_effect=[{'status': 'Active'}, {}, {'status': 'Inactive'}]) as api:
            self.client.close_completed('env1')
        self.assertEqual([c.args[1] for c in api.call_args_list],
                         ['/api/v1/browser/active', '/api/v1/browser/stop', '/api/v1/browser/active'])
        self.assertTrue(all(c.kwargs['params'] == {'user_id': 'env1'} for c in api.call_args_list))

    def test_inactive_does_not_stop_and_unknown_does_not_guess(self):
        with patch.object(self.client, '_remark_request', return_value={'status': 'Inactive'}) as api:
            self.client.close_completed('env1')
            self.assertEqual(api.call_count, 1)
        with patch.object(self.client, '_remark_request', return_value={'status': 'unknown'}) as api:
            with self.assertRaises(BatchStateError):
                self.client.close_completed('env1')
            self.assertEqual(api.call_count, 1)

    def test_stop_response_lost_is_not_retried_in_same_call(self):
        with patch.object(self.client, '_remark_request', side_effect=[{'status': 'Active'}, requests.Timeout('fake')]) as api:
            with self.assertRaises(requests.Timeout):
                self.client.close_completed('env1')
            self.assertEqual(api.call_count, 2)


if __name__ == '__main__':
    unittest.main()
