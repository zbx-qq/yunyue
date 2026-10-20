import base64
import io
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

import requests

from account_creation import profile_remark as remarks
from account_creation.totp_setup import TotpSetupKey


FAKE_KEY = TotpSetupKey(base64.b32encode(b'fictional remark key').decode('ascii').rstrip('='))
PREFIX = 'example@example.test|fake-email-password'


class AppendRemarkTests(unittest.TestCase):
    def test_preserves_prefix_and_adds_only_required_separator_and_trailing_pipe(self):
        for original in ('', PREFIX, PREFIX + '|', PREFIX + '||', PREFIX + ' \n'):
            with self.subTest(original=original):
                expected = original + ('|' if original and not original.endswith('|') else '') + FAKE_KEY.reveal() + '|'
                self.assertEqual(remarks.append_totp_key(original, FAKE_KEY), expected)

    def test_same_key_at_end_is_not_duplicated(self):
        for suffix in ('', '|', '||'):
            original = PREFIX + '|' + FAKE_KEY.reveal() + suffix
            expected = original if original.endswith('|') else original + '|'
            self.assertEqual(remarks.append_totp_key(original, FAKE_KEY), expected)

    def test_different_key_preserves_all_prior_content(self):
        original = PREFIX + '|OLD-KEY|'
        self.assertEqual(remarks.append_totp_key(original, FAKE_KEY), original + FAKE_KEY.reveal() + '|')

    def test_same_key_in_middle_is_not_duplicated(self):
        with self.assertRaises(remarks.ProfileRemarkReviewRequired):
            remarks.append_totp_key(PREFIX + '|' + FAKE_KEY.reveal() + '|other-field', FAKE_KEY)

    def test_invalid_types_and_oversized_remark_stop(self):
        for original, key in ((None, FAKE_KEY), (PREFIX, 'raw-key'), ('x' * 20000, FAKE_KEY)):
            with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                remarks.append_totp_key(original, key)
            self.assertNotIn(FAKE_KEY.reveal(), str(caught.exception))


class RemarkApiTests(unittest.TestCase):
    def setUp(self):
        slot = patch.object(remarks.profiles.AdsPowerProfileClient, 'api_slot', side_effect=nullcontext)
        slot.start()
        self.addCleanup(slot.stop)
        self.session = MagicMock()
        self.session.__enter__.return_value = self.session
        patcher = patch.object(remarks.requests, 'Session', return_value=self.session)
        self.factory = patcher.start()
        self.addCleanup(patcher.stop)
        self.client = remarks.AdsPowerRemarkClient(api_key='fake-api-key')

    def response(self, body, status=200):
        self.session.request.return_value = MagicMock(status_code=status, json=MagicMock(return_value=body))

    def test_get_uses_exact_id_and_unique_matching_row(self):
        self.response({'code': 0, 'data': {'list': [
            {'user_id': 'other-env', 'remark': 'other-private'}, {'user_id': 'fake-env', 'remark': PREFIX},
        ]}})
        self.assertEqual(self.client.get_remark(' fake-env '), PREFIX)
        self.session.request.assert_called_once_with('GET', self.client.base_url + '/api/v1/user/list',
            headers={'Authorization': 'Bearer fake-api-key'}, timeout=(10, 30), allow_redirects=False,
            params={'user_id': 'fake-env', 'page': 1, 'page_size': 100})
        self.assertFalse(self.session.trust_env)

    def test_update_only_sends_user_id_and_remark(self):
        self.response({'code': 0, 'data': {}})
        expected = remarks.append_totp_key(PREFIX, FAKE_KEY)
        self.client.set_remark('fake-env', expected)
        self.session.request.assert_called_once_with('POST', self.client.base_url + '/api/v1/user/update',
            headers={'Authorization': 'Bearer fake-api-key'}, timeout=(10, 30), allow_redirects=False,
            json={'user_id': 'fake-env', 'remark': expected})
        self.assertFalse(self.session.trust_env)

    def test_missing_wrong_duplicate_or_invalid_remark_stops(self):
        for rows in ([], [{'user_id': 'other', 'remark': PREFIX}],
                     [{'user_id': 'fake-env', 'remark': PREFIX}] * 2,
                     [{'user_id': 'fake-env', 'remark': None}], None):
            with self.subTest(rows=rows):
                self.response({'code': 0, 'data': {'list': rows}})
                with self.assertRaises(remarks.ProfileRemarkReviewRequired):
                    self.client.get_remark('fake-env')

    def test_invalid_input_never_requests(self):
        for environment_id in ('', ' ', None):
            with self.assertRaises(remarks.ProfileRemarkReviewRequired):
                self.client.get_remark(environment_id)
        with self.assertRaises(remarks.ProfileRemarkReviewRequired):
            self.client.set_remark('fake-env', None)
        self.factory.assert_not_called()

    def test_http_or_malformed_response_is_uncertain_for_write_and_does_not_retry(self):
        for status, body in ((302, {}), (500, {}), (200, {}), (200, {'code': False}), (200, {'code': '0'})):
            with self.subTest(status=status, body=body):
                self.session.request.reset_mock()
                self.response(body, status)
                with self.assertRaises(remarks._RemarkWriteUncertain):
                    self.client.set_remark('fake-env', PREFIX)
                self.session.request.assert_called_once()

    def test_rejected_api_does_not_echo_secret(self):
        self.response({'code': -1, 'msg': PREFIX + FAKE_KEY.reveal()})
        with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
            self.client.set_remark('fake-env', PREFIX)
        self.assertNotIn(FAKE_KEY.reveal(), str(caught.exception))
        self.assertNotIn('fake-email-password', str(caught.exception))

    def test_transport_error_and_invalid_json_are_sanitized(self):
        for method in ('GET', 'POST'):
            with self.subTest(method=method):
                self.session.request.side_effect = requests.Timeout(PREFIX + FAKE_KEY.reveal())
                with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                    self.client._remark_request(method, '/fake')
                self.assertNotIn(FAKE_KEY.reveal(), str(caught.exception))
        self.session.request.side_effect = None
        self.response({})
        self.session.request.return_value.json.side_effect = ValueError(FAKE_KEY.reveal())
        with self.assertRaises(remarks._RemarkWriteUncertain) as caught:
            self.client.set_remark('fake-env', PREFIX)
        self.assertNotIn(FAKE_KEY.reveal(), str(caught.exception))


class SaveRemarkTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        patcher = patch.object(remarks, 'AdsPowerRemarkClient', return_value=self.client)
        self.factory = patcher.start()
        self.addCleanup(patcher.stop)
        self.expected = remarks.append_totp_key(PREFIX, FAKE_KEY)

    def save(self):
        return remarks.save_totp_key_to_remark(' fake-env ', FAKE_KEY, base_url='http://localhost:50325', api_key='fake-key')

    def test_update_then_read_back_exact_value_without_printing(self):
        self.client.get_remark.side_effect = [PREFIX, PREFIX, self.expected]
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(self.save(), 'verified')
        self.factory.assert_called_once_with('http://localhost:50325', api_key='fake-key')
        self.client.set_remark.assert_called_once_with('fake-env', self.expected)
        self.assertEqual([call.args for call in self.client.get_remark.call_args_list], [('fake-env',)] * 3)
        self.assertEqual(output.getvalue(), '')

    def test_same_key_with_final_pipe_is_read_back_without_reposting(self):
        self.client.get_remark.side_effect = [self.expected, self.expected]
        self.assertEqual(self.save(), 'verified')
        self.client.set_remark.assert_not_called()

    def test_same_key_without_final_pipe_stops_readonly_without_rewriting(self):
        original = self.expected[:-1]
        self.client.get_remark.side_effect = [original, original, self.expected]
        with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
            self.save()
        self.assertEqual(caught.exception.diagnostic.reason, 'separator_missing')
        self.client.set_remark.assert_not_called()

    def test_changed_remark_before_write_stops_without_overwriting(self):
        self.client.get_remark.side_effect = [PREFIX, PREFIX + '|manual-change']
        with self.assertRaises(remarks.ProfileRemarkReviewRequired):
            self.save()
        self.client.set_remark.assert_not_called()

    def test_timeout_after_delivered_write_can_be_confirmed_by_readback(self):
        self.client.get_remark.side_effect = [PREFIX, PREFIX, self.expected]
        self.client.set_remark.side_effect = remarks._RemarkWriteUncertain('需核查')
        self.assertEqual(self.save(), 'verified')
        self.client.set_remark.assert_called_once()

    def test_uncertain_write_without_matching_readback_stops_and_does_not_retry(self):
        self.client.get_remark.side_effect = [PREFIX, PREFIX, PREFIX]
        self.client.set_remark.side_effect = remarks._RemarkWriteUncertain('需核查')
        with self.assertRaises(remarks.ProfileRemarkReviewRequired):
            self.save()
        self.client.set_remark.assert_called_once()

    def test_rejected_write_stops_without_claiming_verified(self):
        self.client.get_remark.side_effect = [PREFIX, PREFIX]
        self.client.set_remark.side_effect = remarks.ProfileRemarkReviewRequired('拒绝')
        with self.assertRaises(remarks.ProfileRemarkReviewRequired):
            self.save()
        self.client.set_remark.assert_called_once()
        self.assertEqual(self.client.get_remark.call_count, 2)

    def test_readback_failure_or_prefix_mismatch_is_not_success(self):
        for result in (remarks.ProfileRemarkReviewRequired('无法回读'), 'changed-prefix|' + FAKE_KEY.reveal() + '|'):
            with self.subTest(failed=isinstance(result, Exception)):
                self.client.get_remark.side_effect = [PREFIX, PREFIX, result]
                with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                    self.save()
                self.assertNotIn(FAKE_KEY.reveal(), str(caught.exception))

    def test_invalid_environment_or_key_never_creates_client(self):
        for environment_id, key in (('', FAKE_KEY), ('fake-env', None)):
            with self.assertRaises(remarks.ProfileRemarkReviewRequired):
                remarks.save_totp_key_to_remark(environment_id, key)
        self.factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
