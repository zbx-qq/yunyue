"""Page-only supplement: invented pages, temporary state, no real account/network."""
from dataclasses import replace
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import Locator
from account_creation.page_completion import CompletionJob, CompletionState, CompletionReviewRequired, run_completion
from account_creation.registration import RegistrationReviewRequired
from task_queue.page_completion_node import CompletionNode
from task_queue import page_completion_node as node_module
from shared.environment_lock import environment_lock, EnvironmentInUse
from tests import test_account_creation_page_workflow as fixtures

NAME, PAGE_ID = fixtures.NAME, fixtures.PAGE_ID


def job(**updates):
    return replace(CompletionJob('supplement-offline', 'account-' + 'a' * 64, 'offline-env', NAME, NAME,
        'create', True, True, True, source_refusal='account_too_new', previous_page_name=NAME, not_before=1), **updates)


class CompletionStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_source_conditions_and_ambiguous_creation_blocked(self):
        for change in ({'source_closed': False}, {'sync_confirmed': False}, {'personal_complete': False},
                       {'not_before': 99999999999}, {'source_refusal': 'step1_unconfirmed_after_retries'},
                       {'source_refusal': 'already_managed_page_name'}, {'source_refusal': 'generic_location_name'},
                       {'expected_page_id': PAGE_ID}, {'not_before': 0}, {'mode': 'resume'}):
            with self.subTest(change=change), self.assertRaises(CompletionReviewRequired):
                job(**change).validate()

    def test_changed_job_cannot_replace_state_and_names_not_stored(self):
        original = CompletionState(job(), self.temp.name)
        before = original.path.read_bytes()
        with self.assertRaises(CompletionReviewRequired):
            CompletionState(job(page_name='Different Page'), self.temp.name)
        self.assertEqual(original.path.read_bytes(), before)
        self.assertNotIn(NAME, before.decode())

    def test_original_progress_not_reset_and_resume_requires_steps(self):
        state = CompletionState(job(mode='resume', source_step='customize'), self.temp.name)
        self.assertEqual(state.page_status('submit'), 'done')
        self.assertEqual(state.page_status('contact'), 'done')
        self.assertIsNone(state.page_status('customize'))
        with self.assertRaises(CompletionReviewRequired):
            state.mark_page('submit', 'attempting')
        with self.assertRaises(CompletionReviewRequired):
            state.finish_page(PAGE_ID)

    def test_failed_creation_needs_durable_screenshot_and_bound_wait_condition(self):
        state = CompletionState(job(), self.temp.name)
        state.adopt_creation_form(); state.mark_page('submit', 'attempting')
        with self.assertRaises(CompletionReviewRequired):
            state.finish_page_unavailable('step1_unconfirmed_after_retries')
        with self.assertRaises(CompletionReviewRequired):
            CompletionState(job(not_before=2), self.temp.name)


class CompletionBrowserTests(unittest.TestCase):
    state, home = fixtures.PageStateTests.state, fixtures.PageStateTests.home
    setUp = fixtures.PageWorkflowBrowserTests.setUp
    setUpClass = classmethod(fixtures.PageWorkflowBrowserTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.PageWorkflowBrowserTests.tearDownClass.__func__)
    refusal_on_submit = fixtures.PageWorkflowBrowserTests.refusal_on_submit

    def supplement_state(self, spec):
        return CompletionState(spec, Path(self.temp.name) / 'supplements')

    def test_complete_only_page_and_keep_original_workflow(self):
        spec = job(); state = self.supplement_state(spec)
        original = self.state().path.read_bytes()
        result = run_completion(self.page, spec, state, check_lease=lambda j: True, timeout_ms=300)
        self.assertEqual((result['outcome'], result['page_id']), ('completed', PAGE_ID))
        self.assertEqual(self.state().path.read_bytes(), original)
        with patch.object(Locator, 'click', side_effect=AssertionError('No replay')):
            self.assertEqual(run_completion(self.page, spec, self.supplement_state(spec),
                check_lease=lambda j: True, timeout_ms=300)['page_id'], PAGE_ID)

    def test_page_name_change_keeps_personal_identity(self):
        new_name = 'Example Studio'
        self.page.evaluate('''({old,name})=>{
            for(const key of ['contact','customize','whatsapp','audience','notifications','result'])
                screens[key]=screens[key].replaceAll(old,name);
        }''', {'old': NAME, 'name': new_name})
        spec = job(page_name=new_name, source_refusal='generic_location_name')
        result = run_completion(self.page, spec, self.supplement_state(spec),
                                check_lease=lambda j: True, timeout_ms=300)
        self.assertEqual(result['page_id'], PAGE_ID)
        self.assertEqual(self.state().record['steps']['home'], 'done')

    def test_restored_refused_form_changes_only_explicit_page_name(self):
        self.page.evaluate("show('form')")
        from account_creation.page_creation import prepare_page_creation_form
        prepare_page_creation_form(self.page, NAME, status='prepared', timeout_ms=300)
        new_name='Example Studio'
        self.page.evaluate('''({old,name})=>{
            for(const key of ['contact','customize','whatsapp','audience','notifications','result'])
                screens[key]=screens[key].replaceAll(old,name);
            const header=document.createElement('div');header.innerHTML=
              '<button id="identity-avatar" aria-label="Your profile" aria-expanded="false">Account</button>'+
              '<div id="identity-menu" role="dialog" aria-label="Your profile" hidden>'+
              '<a href="/me/">'+old+'</a><button>See all profiles</button></div>';
            document.body.append(header);
            document.addEventListener('click',e=>{if(e.target.id==='submit')header.remove()});
            document.getElementById('identity-avatar').addEventListener('click',e=>{
                const visible=e.target.getAttribute('aria-expanded')==='true';
                e.target.setAttribute('aria-expanded',String(!visible));
                document.getElementById('identity-menu').hidden=visible;
            });
        }''',{'old':NAME,'name':new_name})
        spec=job(page_name=new_name,source_refusal='generic_location_name')
        original=self.state().path.read_bytes()
        result=run_completion(self.page,spec,self.supplement_state(spec),check_lease=lambda j:True,timeout_ms=300)
        self.assertEqual(result['page_id'],PAGE_ID)
        self.assertEqual(self.state().path.read_bytes(),original)
        self.assertNotIn('entry',self.page.evaluate('events'))

    def test_resume_does_not_create_or_repeat_earlier_steps(self):
        self.page.evaluate("show('customize')")
        self.page.evaluate('history.replaceState({},"","/pages/creation/")')
        spec = job(mode='resume', source_step='customize')
        result = run_completion(self.page, spec, self.supplement_state(spec),
                                check_lease=lambda j: True, timeout_ms=300)
        self.assertEqual(result['page_id'], PAGE_ID)
        events = self.page.evaluate('events')
        for event in ('avatar', 'profiles', 'entry', 'started', 'submit', 'contact'):
            self.assertNotIn(event, events)

    def test_lost_resume_surface_never_opens_create_entry(self):
        spec = job(mode='resume', source_step='customize')
        with self.assertRaises((RegistrationReviewRequired, AssertionError)):
            run_completion(self.page, spec, self.supplement_state(spec), check_lease=lambda j: True, timeout_ms=100)
        self.assertEqual(self.page.evaluate('events'), [])

    def test_no_lease_means_no_page_action(self):
        spec = job()
        with patch.object(Locator, 'click', side_effect=AssertionError('No unsafe click')):
            with self.assertRaises(CompletionReviewRequired):
                run_completion(self.page, spec, self.supplement_state(spec), check_lease=lambda j: False, timeout_ms=100)
        self.assertEqual(self.page.evaluate('events'), [])

    def test_explicit_new_account_refusal_is_terminal_without_replay(self):
        self.refusal_on_submit('Your account is too new to create a Page. Please try again in one hour.')
        spec = job(); state = self.supplement_state(spec)
        result = run_completion(self.page, spec, state, check_lease=lambda j: True, timeout_ms=300)
        self.assertEqual((result['outcome'], result['restriction']), ('unavailable', 'account_too_new'))
        with patch.object(Locator, 'click', side_effect=AssertionError('No replay')):
            run_completion(self.page, spec, state, check_lease=lambda j: True, timeout_ms=300)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 1)

    def test_four_real_clicks_preserve_failure_proof_before_terminal_result(self):
        from account_creation import page_submit_fallback
        from account_creation.page_completion import execute_with_retries
        self.refusal_on_submit('Something went wrong. Please try again later.')
        spec = job(); state = self.supplement_state(spec)
        with patch.object(page_submit_fallback, 'SCREENSHOT_DIRECTORY', Path(self.temp.name)/'evidence'):
            result = execute_with_retries(self.page, spec, state, check_lease=lambda j: True,
                                          sleep=lambda seconds: None, timeout_ms=300)
            self.assertTrue(page_submit_fallback.valid_screenshot_file(
                state.record['page_creation']['screenshot'], digest=state.path.stem))
        self.assertEqual(result['restriction'], page_submit_fallback.EXHAUSTED_REASON)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 4)


class StandbyNodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'node_id': 'node13', 'data_directory': str(self.root),
                       'api_key_file': str(self.root / 'missing.key'),
                       'execution_enabled': False, 'integration_ready': False}

    def test_default_standby_never_claims_starts_or_reports(self):
        node = CompletionNode(self.config, session=MagicMock())
        with patch.object(node, 'call', side_effect=AssertionError('Standby must not contact coordinator')):
            node.tick()
        self.assertFalse(node.status()['execution_enabled'])
        self.assertEqual(node.status()['phase'], 'standby')
        with self.assertRaises(RuntimeError):
            node.execute({})

    def enabled_node(self):
        for filename in ('cert.pem', 'token'):
            (self.root / filename).write_text('offline')
        cfg = {**self.config, 'execution_enabled': True, 'integration_ready': True,
               'coordinator': 'https://192.168.10.78:8088',
               'tls_certificate': str(self.root / 'cert.pem'), 'node_token_file': str(self.root / 'token')}
        node = CompletionNode(cfg); node.checks = {'adspower_api': True}
        return node

    def test_interrupted_job_blocks_new_work_without_replay(self):
        node = self.enabled_node()
        self.assertTrue(node.execution_allowed())
        (self.root / 'jobs').mkdir(); (self.root / 'jobs/task.dpapi').write_bytes(b'offline')
        self.assertFalse(node.execution_allowed())

    def test_lease_for_other_job_cannot_authorize_this_environment(self):
        node = self.enabled_node(); spec = job(); lease = 'a'*32
        reply = {'owned': True, 'node_id': 'node13', 'job_id': spec.job_id,
                 'environment': spec.environment, 'lease_id': lease}
        node.call = MagicMock(return_value=reply)
        self.assertTrue(node.lease(spec, lease))
        for change in ({'job_id': 'other'}, {'environment': 'other'}, {'lease_id': 'b'*32}):
            node.call.return_value = {**reply, **change}
            self.assertFalse(node.lease(spec, lease))

    def test_unconfirmed_window_still_consumes_capacity(self):
        node = self.enabled_node()
        (self.root / 'blocked-windows').mkdir()
        (self.root / 'blocked-windows/offline.json').write_text('{"closed":false}')
        self.assertFalse(node.execution_allowed())

    def test_result_redelivery_never_reexecutes_business(self):
        node = self.enabled_node(); (self.root / 'outbox').mkdir()
        (self.root / 'outbox/task.dpapi').write_bytes(b'offline')
        node.cipher = MagicMock(); node.cipher.open.return_value = {'job_id': 'task', 'outcome': 'completed'}
        node.call = MagicMock(return_value={'accepted': True})
        with patch.object(node, 'execute', side_effect=AssertionError('No business replay')):
            node.flush_outbox()
        node.call.assert_called_once_with('/page-worker/result', {'job_id': 'task', 'outcome': 'completed'})
        self.assertFalse((self.root / 'outbox/task.dpapi').exists())

    def execution_fixture(self):
        node=self.enabled_node();node.client=MagicMock()
        node.client.base_url='http://127.0.0.1:50325'
        node.client._remark_request.return_value={'status':'Inactive'}
        node.client.start_environment.return_value='ws://offline'
        node.lease=MagicMock(return_value=True)
        node.cipher=MagicMock();node.cipher.seal.side_effect=lambda data,identity:json.dumps(data).encode()
        page=MagicMock();page.url='https://www.facebook.com/'
        page.screenshot.side_effect=RuntimeError('offline screenshot unavailable')
        driver=MagicMock();driver.chromium.connect_over_cdp.return_value.contexts=[type('Context',(),{'pages':[page]})()]
        manager=MagicMock();manager.__enter__.return_value=driver
        payload={'job':vars(job()),'lease_id':'a'*32}
        return node,payload,manager

    def test_success_closes_under_same_local_environment_guard(self):
        node,payload,manager=self.execution_fixture()
        def close(environment):
            with self.assertRaises(EnvironmentInUse):
                with environment_lock(environment,self.root/'locks'):
                    self.fail('Guard released before close')
        node.client.close_completed.side_effect=close
        with patch.object(node_module,'sync_playwright',return_value=manager), \
                patch.object(node_module,'browser_start_slot',return_value=nullcontext()), \
                patch.object(node_module,'execute_with_retries',return_value={'outcome':'completed','page_id':PAGE_ID}):
            node.execute(payload)
        node.client.close_completed.assert_called_once()
        result=json.loads((self.root/'outbox/supplement-offline.dpapi').read_bytes())
        self.assertTrue(result['window_closed'])

    def test_failure_evidence_write_failure_preserves_window_and_capacity(self):
        node,payload,manager=self.execution_fixture()
        original=node_module.atomic_bytes
        def save(path,data):
            if 'evidence' in path.parts:raise OSError('offline storage failure')
            return original(path,data)
        with patch.object(node_module,'sync_playwright',return_value=manager), \
                patch.object(node_module,'browser_start_slot',return_value=nullcontext()), \
                patch.object(node_module,'execute_with_retries',side_effect=RuntimeError('offline failure')), \
                patch.object(node_module,'atomic_bytes',side_effect=save):
            node.execute(payload)
        node.client.close_completed.assert_not_called()
        self.assertTrue(node.blocked_windows())

    def test_ambiguous_start_is_not_retried_or_closed_and_blocks_capacity(self):
        node,payload,manager=self.execution_fixture()
        node.client.start_environment.side_effect=RuntimeError('offline uncertain start')
        with patch.object(node_module,'browser_start_slot',return_value=nullcontext()):
            node.execute(payload)
        node.client.start_environment.assert_called_once()
        node.client.close_completed.assert_not_called()
        self.assertTrue(node.blocked_windows())

    def test_close_failure_does_not_repeat_business_or_release_capacity(self):
        node,payload,manager=self.execution_fixture()
        node.client.close_completed.side_effect=RuntimeError('offline close failure')
        with patch.object(node_module,'sync_playwright',return_value=manager), \
                patch.object(node_module,'browser_start_slot',return_value=nullcontext()), \
                patch.object(node_module,'execute_with_retries',return_value={'outcome':'completed','page_id':PAGE_ID}) as execute:
            node.execute(payload)
        execute.assert_called_once();node.client.close_completed.assert_called_once()
        self.assertTrue(node.blocked_windows())
        result=json.loads((self.root/'outbox/supplement-offline.dpapi').read_bytes())
        self.assertEqual(result['outcome'],'completed')
        self.assertFalse(result['window_closed'])


if __name__ == '__main__':
    unittest.main()
