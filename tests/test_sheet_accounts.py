import unittest
import requests
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

from task_queue.sheet_accounts import SheetClient, SheetError, account_from_row, serial_number, completion_date


SOURCE = 'fixture-sheet/Sheet1'


def candidate(**changes):
    return {'rowNumber': 2, 'email': 'one@example.invalid', 'email_password': 'fixture-mail-secret',
            'name': 'Example User', 'proxy': 'proxy.invalid:443:fixture-user:fixture-proxy-secret',
            'status': 'NEW', 'adsPowerId': '', **changes}


class SheetTests(unittest.TestCase):
    def client(self, replies):
        session = Mock()
        session.post.side_effect = [Mock(json=Mock(return_value=data)) for data in replies]
        return SheetClient('https://script.google.com/macros/s/fixture/exec', 'fixture-token',
                           'fixture-sheet', session=session), session

    def page(self, rows, **changes):
        return {'success': True, 'apiVersion': 'v5', 'source': SOURCE, 'offset': 0,
                'total': len(rows), 'hasMore': False, 'rows': rows, **changes}

    def test_only_new_and_empty_number_eligible(self):
        for row in (candidate(status='DONE'), candidate(status='new'), candidate(adsPowerId='2058')):
            with self.assertRaises(SheetError):
                account_from_row(SOURCE, row)

    def test_mapping_socks5_credentials_and_stable_identity(self):
        first = account_from_row(SOURCE, candidate())
        moved = account_from_row(SOURCE, candidate(rowNumber=88, email=' ONE@EXAMPLE.INVALID '))
        self.assertEqual(first.task_id, moved.task_id)
        self.assertEqual(first.fingerprint, moved.fingerprint)
        self.assertEqual(first.config['proxy']['port'], 443)
        self.assertEqual(first.config['remark'], 'one@example.invalid')
        self.assertEqual(first.config['email_password'], 'fixture-mail-secret')
        self.assertNotIn('fixture-mail-secret', repr(first))
        self.assertNotEqual(first.task_id, account_from_row('different/Sheet1', candidate()).task_id)

    def test_password_colons_and_optional_proxy_credentials(self):
        self.assertEqual(account_from_row(SOURCE, candidate(proxy='proxy.invalid:80:u:a:b')).config['proxy']['password'], 'a:b')
        self.assertEqual(account_from_row(SOURCE, candidate(proxy='proxy.invalid:80::')).config['proxy']['username'], '')

    def test_credentials_first_proxy_matches_original_format_and_keeps_password_colons(self):
        first=account_from_row(SOURCE,candidate(proxy='fixture-user:fixture-proxy-secret:proxy.invalid:443'))
        original=account_from_row(SOURCE,candidate())
        self.assertEqual(first.config,original.config)
        self.assertEqual(first.fingerprint,original.fingerprint)
        colon=account_from_row(SOURCE,candidate(proxy='fixture-user:secret:with:colons:proxy.invalid:6616'))
        self.assertEqual(colon.config['proxy'],{'host':'proxy.invalid','port':6616,
            'username':'fixture-user','password':'secret:with:colons'})

    def test_invalid_credentials_first_proxy_stays_invalid_without_echo(self):
        for proxy in ('user:private:host:0','user:private:host:65536','user:private:bad host:6616',
                      'user:private:host:bad-port','user::host:6616',':private:host:6616'):
            with self.assertRaises(SheetError) as raised:
                account_from_row(SOURCE,candidate(proxy=proxy))
            self.assertNotIn('private',str(raised.exception))

    def test_invalid_proxy_and_fields_are_rejected_without_echo(self):
        for values in ({'proxy': 'socks5://user:private@host:80'}, {'proxy': 'host:0:u:p'},
                       {'proxy': 'host:443:u:'}, {'proxy': 'host:x:u:p'}, {'name': 'One'},
                       {'email_password': ''}, {'email': 'bad address'}):
            with self.assertRaises(SheetError) as error:
                account_from_row(SOURCE, candidate(**values))
            self.assertNotIn('private', str(error.exception))

    def test_all_pages_are_read_before_import(self):
        first = [candidate(email=f'u{i}@example.invalid') for i in range(100)]
        client, session = self.client([self.page(first, total=101, hasMore=True),
                                      self.page([candidate(email='last@example.invalid')], total=101, offset=100)])
        self.assertEqual(len(client.pending()), 101)
        self.assertEqual(session.post.call_args.kwargs['json']['offset'], 100)
        self.assertEqual(session.post.call_args.kwargs['json']['action'], 'read_pending')

    def test_duplicate_or_changing_pagination_is_rejected(self):
        for replies in ([self.page([candidate(), candidate(rowNumber=3)])],
                        [self.page([], total=3, hasMore=True)],
                        [self.page([candidate()], total=2, hasMore=True), self.page([], total=0, offset=1)]):
            client, _ = self.client(replies)
            with self.assertRaises(SheetError):
                client.pending()

    def test_server_error_never_echoes_response_credentials(self):
        client, _ = self.client([{'success': False, 'error': 'fixture-mail-secret'}])
        with self.assertRaises(SheetError) as error:
            client.pending()
        self.assertNotIn('fixture-mail-secret', str(error.exception))

    @patch('task_queue.sheet_accounts.time.sleep')
    def test_read_transport_failures_retry_without_leaking_details(self, sleep):
        for error, text in ((requests.Timeout('private-token'), '超时'),
                            (requests.ConnectionError('private-token'), '连接失败')):
            client, session = self.client([])
            session.post.side_effect = error
            with self.assertRaisesRegex(SheetError, text) as raised:
                client.call('read_pending', limit=100, offset=0)
            self.assertNotIn('private-token', str(raised.exception))
            self.assertEqual(session.post.call_count, 4)
        client, session = self.client([])
        response = requests.Response()
        response.status_code = 503
        session.post.side_effect = requests.HTTPError('private-token', response=response)
        with self.assertRaisesRegex(SheetError, 'HTTP 503'):
            client.call('read')
        client, session = self.client([])
        session.post.side_effect = None
        session.post.return_value.json.side_effect = ValueError('private-token')
        with self.assertRaisesRegex(SheetError, '非JSON'):
            client.call('read')

    def test_old_version_or_wrong_source_is_rejected(self):
        for value in ({'apiVersion': 'v4'}, {'source': 'other/Sheet1'}):
            client, _ = self.client([self.page([], **value)])
            with self.assertRaises(SheetError):
                client.pending()

    def test_update_sends_number_and_date_and_verifies_both(self):
        client, session = self.client([self.page([], row={'email': 'one@example.invalid', 'adsPowerId': '2058', 'completed_on': '2026-10-19'})])
        client.write_result('one@example.invalid', '2058', '2026-10-19')
        self.assertEqual(session.post.call_args.kwargs['json']['updates'], {'adsPowerId': '2058', 'completed_on': '2026-10-19'})
        client, _ = self.client([self.page([], row={'email': 'other@example.invalid', 'adsPowerId': '2058', 'completed_on': '2026-10-19'})])
        with self.assertRaises(SheetError):
            client.write_result('one@example.invalid', '2058', '2026-10-19')

    def test_serial_requires_positive_ascii_digits(self):
        for value in ('', '0', '000', 'env-001', 2058, None, '=2058', '２０５８'):
            with self.assertRaises(SheetError):
                serial_number(value)

    def test_completion_date_requires_real_day_without_time(self):
        for value in (None, '', '2026-2-03', '2026-02-30', '2026-10-20T00:00:00', '2026年10月20日', '2026-10-20Z'):
            with self.assertRaises(SheetError):
                completion_date(value)
        self.assertEqual(completion_date('2024-02-29'), '2024-02-29')

    def test_number_confirmation_without_correct_date_is_not_delivery(self):
        for value in (None, '2026-10-20'):
            client, _ = self.client([self.page([], row={'email': 'one@example.invalid',
                'adsPowerId': '2058', 'completed_on': value})])
            with self.assertRaises(SheetError):
                client.write_result('one@example.invalid', '2058', '2026-10-19')

    def test_only_google_exec_url_allowed(self):
        for url in ('http://script.google.com/macros/s/a/exec', 'https://example.invalid/exec',
                    'https://script.google.com/macros/s/a/dev'):
            with self.assertRaises(SheetError):
                SheetClient(url, 'fixture-token', 'fixture-sheet')

    def test_page_result_must_be_echoed_and_status_is_never_sent(self):
        for echo in (None, '无法创建主页'):
            client, session = self.client([self.page([], row={'email': 'one@example.invalid',
                'adsPowerId': '2058', 'completed_on': '2026-10-19', 'page_creation_result': echo})])
            if echo is None:
                with self.assertRaises(SheetError):
                    client.write_result('one@example.invalid', '2058', '2026-10-19', page_creation_result='无法创建主页')
            else:
                client.write_result('one@example.invalid', '2058', '2026-10-19', page_creation_result='无法创建主页')
            updates = session.post.call_args.kwargs['json']['updates']
            self.assertEqual(updates, {'adsPowerId': '2058', 'completed_on': '2026-10-19',
                                       'page_creation_result': '无法创建主页'})

    @unittest.skipUnless(shutil.which('node'), 'Node required for offline Apps Script checks')
    def test_apps_script_with_isolated_google_services(self):
        root = Path(__file__).resolve().parents[1]
        completed = subprocess.run([shutil.which('node'), str(root / 'tests/google_sheet_accounts_test.cjs'),
                                    str(root / 'tools/google_sheet_accounts.gs')],
                                   capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == '__main__':
    unittest.main()
