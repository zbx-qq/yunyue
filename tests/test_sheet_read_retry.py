"""Read retries use fictional sessions only; ambiguous writes are never retried here."""
from contextlib import redirect_stdout
import io
import unittest
from unittest.mock import Mock,patch,call
import requests

from task_queue.sheet_accounts import SheetClient,SheetError,SheetReadUnavailable


class ReadRetryTests(unittest.TestCase):
    def setUp(self):
        self.sleep=patch('task_queue.sheet_accounts.time.sleep').start()
        self.addCleanup(patch.stopall)
        self.session=Mock()
        self.client=SheetClient('https://script.google.com/macros/s/fixture/exec','private-token',
                                'fixture',session=self.session)
        self.result={'success':True,'apiVersion':'v5','source':'fixture/Sheet1'}

    def response(self,data=None):
        return Mock(json=Mock(return_value=self.result if data is None else data))

    def test_timeout_then_connection_error_then_success_replays_same_read_only_request(self):
        self.session.post.side_effect=[requests.Timeout('private-token'),requests.ConnectionError('private-token'),self.response()]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.client.call('read_pending',limit=100,offset=100),self.result)
        self.assertEqual(self.sleep.call_args_list,[call(5),call(10)])
        self.assertEqual(self.session.post.call_count,3)
        self.assertTrue(all(c==self.session.post.call_args for c in self.session.post.call_args_list))
        self.assertNotIn('private-token',output.getvalue())

    def test_persistent_timeout_is_typed_and_bounded(self):
        self.session.post.side_effect=requests.Timeout('private-token')
        with self.assertRaises(SheetReadUnavailable) as error,redirect_stdout(io.StringIO()):
            self.client.call('read')
        self.assertNotIn('private-token',str(error.exception))
        self.assertEqual(self.session.post.call_count,4)
        self.assertEqual(self.sleep.call_args_list,[call(5),call(10),call(20)])

    def test_transient_http_status_retries_but_authentication_failure_does_not(self):
        for status in (404,429,500,502,503,504):
            with self.subTest(status=status):
                response=requests.Response();response.status_code=status
                self.session.post.reset_mock()
                self.session.post.side_effect=[requests.HTTPError(response=response),self.response()]
                with redirect_stdout(io.StringIO()):self.client.call('read')
                self.assertEqual(self.session.post.call_count,2)
        response=requests.Response();response.status_code=401
        self.session.post.reset_mock();self.sleep.reset_mock()
        self.session.post.side_effect=requests.HTTPError(response=response)
        with self.assertRaises(SheetError) as error:self.client.call('read')
        self.assertNotIsInstance(error.exception,SheetReadUnavailable)
        self.session.post.assert_called_once();self.sleep.assert_not_called()

    def test_write_timeout_uses_existing_writeback_recovery_without_auto_resend(self):
        self.session.post.side_effect=requests.Timeout('private-token')
        with self.assertRaises(SheetError) as error:
            self.client.call('update',email='fixture@example.invalid',updates={'adsPowerId':'1'})
        self.assertNotIsInstance(error.exception,SheetReadUnavailable)
        self.session.post.assert_called_once();self.sleep.assert_not_called()

    def test_invalid_version_and_source_do_not_retry(self):
        for response in (self.response({**self.result,'apiVersion':'v4'}),
                         self.response({**self.result,'source':'other/Sheet1'})):
            self.session.post.reset_mock();self.session.post.side_effect=None;self.session.post.return_value=response
            with self.assertRaises(SheetError):self.client.call('read')
            self.session.post.assert_called_once();self.sleep.assert_not_called()

    def test_html_then_redirect_404_then_success_retries_only_the_same_read(self):
        response=requests.Response();response.status_code=404
        self.session.post.side_effect=[Mock(json=Mock(side_effect=ValueError('private-token'))),
                                       requests.HTTPError(response=response),self.response()]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.client.call('read_pending',limit=100,offset=0),self.result)
        self.assertEqual(self.sleep.call_args_list,[call(5),call(10)])
        self.assertTrue(all(c==self.session.post.call_args for c in self.session.post.call_args_list))
        self.assertNotIn('private-token',output.getvalue())

    def test_persistent_html_is_bounded_and_never_returns_cached_tasks(self):
        self.session.post.return_value=Mock(json=Mock(side_effect=ValueError('private-token')))
        with self.assertRaises(SheetReadUnavailable),redirect_stdout(io.StringIO()):self.client.call('read_pending')
        self.assertEqual(self.session.post.call_count,4)
        self.assertEqual(self.sleep.call_args_list,[call(5),call(10),call(20)])

    def test_write_html_and_404_never_auto_resend(self):
        for response in (Mock(json=Mock(side_effect=ValueError('private-token'))),None):
            with self.subTest(html=response is not None):
                self.session.post.reset_mock();self.sleep.reset_mock()
                if response is not None:self.session.post.side_effect=None;self.session.post.return_value=response
                else:
                    failure=requests.Response();failure.status_code=404
                    self.session.post.side_effect=requests.HTTPError(response=failure)
                with self.assertRaises(SheetError) as raised:self.client.call('update',updates={})
                self.assertNotIsInstance(raised.exception,SheetReadUnavailable)
                self.session.post.assert_called_once();self.sleep.assert_not_called()

    def test_certificate_error_is_not_treated_as_a_temporary_outage(self):
        self.session.post.side_effect=requests.exceptions.SSLError('private-token')
        with self.assertRaises(SheetError) as error:self.client.call('read')
        self.assertNotIsInstance(error.exception,SheetReadUnavailable)
        self.session.post.assert_called_once();self.sleep.assert_not_called()

    def test_finite_rows_stop_after_target_page_instead_of_scanning_unrelated_tail(self):
        def row(number):
            return {'rowNumber':number,'email':f'fixture{number}@example.invalid','email_password':'fixture',
                    'name':'Example User','proxy':'localhost:1080:u:p','status':'NEW','adsPowerId':''}
        self.session.post.side_effect=[self.response({**self.result,'offset':0,'total':2000,
            'hasMore':True,'rows':[row(322),row(323)]})]
        records=self.client.pending(through_row=322)
        self.assertEqual([r.email for r in records],['fixture322@example.invalid'])
        self.session.post.assert_called_once()

    def test_finite_range_continues_until_target_and_rejects_unordered_row_numbers(self):
        def row(number):
            return {'rowNumber':number,'email':f'fixture{number}@example.invalid','email_password':'fixture',
                    'name':'Example User','proxy':'localhost:1080:u:p','status':'NEW','adsPowerId':''}
        self.session.post.side_effect=[self.response({**self.result,'offset':0,'total':3,'hasMore':True,'rows':[row(320)]}),
            self.response({**self.result,'offset':1,'total':3,'hasMore':True,'rows':[row(322)]})]
        self.assertEqual(len(self.client.pending(through_row=322)),2)
        self.assertEqual(self.session.post.call_count,2)
        self.session.post.side_effect=[self.response({**self.result,'offset':0,'total':2,'hasMore':False,'rows':[row(323),row(322)]})]
        with self.assertRaises(SheetError):self.client.pending(through_row=322)

    def test_page_retry_does_not_import_partial_rows_or_ignore_total_changes(self):
        def row(email):
            return {'email':email,'email_password':'fixture','name':'Example User','proxy':'localhost:1080:u:p','status':'NEW','adsPowerId':''}
        first={**self.result,'offset':0,'total':2,'hasMore':True,'rows':[row('one@example.invalid')]}
        second={**self.result,'offset':1,'total':2,'hasMore':False,'rows':[row('two@example.invalid')]}
        self.session.post.side_effect=[self.response(first),requests.Timeout(),self.response(second)]
        with redirect_stdout(io.StringIO()):accounts=self.client.pending()
        self.assertEqual(len(accounts),2)
        self.assertEqual([x.kwargs['json']['offset'] for x in self.session.post.call_args_list],[0,1,1])
        self.session.post.side_effect=[self.response(first),requests.Timeout(),self.response({**second,'total':3})]
        with self.assertRaises(SheetError),redirect_stdout(io.StringIO()):self.client.pending()


if __name__=='__main__':unittest.main()
