"""公共主页完整装配：临时断点、虚构HTML、所有网络拦截。"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import Locator, sync_playwright, TimeoutError as PlaywrightTimeoutError

from account_creation import page_workflow, webmail, workflow
from account_creation.page_creation import PageCreationReviewRequired
from account_creation.registration import RegistrationReviewRequired
from account_creation.workflow_state import WorkflowState, STEPS, PAGE_STEPS
from account_creation import page_submit_fallback


NAME = 'Sample Person'
PAGE_ID = '700000000000001'


class PageStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def state(self, required=True):
        return WorkflowState('offline-env', 'a' * 64, directory=self.temp.name, require_page_creation=required)

    def home(self):
        state = self.state()
        state.metadata('key_digest', 'b' * 64)
        for step in STEPS:
            state.mark(step)
        return state

    def all_but_verify(self):
        state = self.home()
        for step in PAGE_STEPS[:-1]:
            state.mark_page(step, 'attempting')
            state.mark_page(step)
        state.remember_page_id(PAGE_ID)
        return state

    def test_home_does_not_set_date_for_new_full_flow(self):
        state = self.home()
        self.assertTrue(self.state().record['page_required'])
        self.assertIsNone(state.record['completed_on'])
        self.assertEqual(state.first_unfinished(), 'page_creation')
        with self.assertRaises(RegistrationReviewRequired):
            state.finish_page(PAGE_ID)

    def test_first_verified_id_and_date_atomic_and_immutable_across_days(self):
        state = self.all_but_verify()
        self.assertIsNone(state.record['completed_on'])
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-22'):
            state.finish_page(PAGE_ID)
        loaded = self.state()
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-23') as clock:
            loaded.finish_page(PAGE_ID)
        clock.assert_not_called()
        self.assertEqual(self.state().record['completed_on'], '2026-10-22')
        self.assertEqual(self.state().record['page_creation']['page_id'], PAGE_ID)
        self.assertIsNone(self.state().first_unfinished())
        with self.assertRaises(RegistrationReviewRequired):
            loaded.finish_page('700000000000002')

    def test_out_of_order_rewind_and_premature_id_rejected(self):
        state = self.home()
        for callback in (lambda: state.mark_page('submit', 'attempting'),
                         lambda: state.remember_page_id(PAGE_ID),
                         lambda: state.mark_page('verify'), lambda: state.mark_page('unknown')):
            with self.assertRaises(RegistrationReviewRequired):
                callback()
        state.mark_page('avatar')
        with self.assertRaises(RegistrationReviewRequired):
            state.mark_page('avatar', 'attempting')

    def test_corrupt_page_records_and_premature_date_rejected(self):
        state = self.home()
        original = json.loads(state.path.read_text())
        for page in ({'steps': {'submit': 'done'}, 'page_id': None},
                     {'steps': {}, 'page_id': PAGE_ID}, {'steps': {'avatar': 'skipped'}, 'page_id': None},
                     {'steps': {}, 'page_id': 123}, {'steps': {}, 'page_id': None, 'unknown': True}):
            with self.subTest(page=page):
                state.path.write_text(json.dumps({**original, 'page_creation': page}))
                with self.assertRaises(RegistrationReviewRequired):
                    self.state()
        state.path.write_text(json.dumps({**original, 'completed_on': '2026-10-22'}))
        with self.assertRaises(RegistrationReviewRequired):
            self.state()

    def test_old_complete_stays_legacy_and_unknown_date_stays_missing(self):
        state = self.state(False)
        state.metadata('key_digest', 'b' * 64)
        for step in STEPS:
            state.mark(step)
        original = json.loads(state.path.read_text())
        for date in (None, '2026-10-20'):
            record = {k: v for k, v in original.items() if k not in ('page_creation', 'page_required')}
            record['completed_on'] = date
            state.path.write_text(json.dumps(record))
            before = state.path.read_bytes()
            loaded = self.state(True)
            self.assertFalse(loaded.record['page_required'])
            self.assertEqual(loaded.record['completed_on'], date)
            self.assertEqual(state.path.read_bytes(), before)

    def test_old_unfinished_upgrades_without_resetting_prior_steps(self):
        state = self.state(False)
        state.mark('profile')
        record = {k: v for k, v in state.record.items() if k not in ('page_creation', 'page_required')}
        state.path.write_text(json.dumps(record))
        loaded = self.state(True)
        self.assertTrue(loaded.record['page_required'])
        self.assertEqual(loaded.status('profile'), 'done')
        loaded.mark('avatar', 'attempting')
        self.assertTrue(self.state().record['page_required'])

    def test_atomic_final_write_failure_does_not_report_completed(self):
        state = self.all_but_verify()
        state.mark_page('verify', 'attempting')
        with patch('account_creation.workflow_state.os.replace', side_effect=OSError('offline')):
            with self.assertRaises(RegistrationReviewRequired):
                state.finish_page(PAGE_ID)
        loaded = self.state()
        self.assertEqual(loaded.page_status('verify'), 'attempting')
        self.assertIsNone(loaded.record['completed_on'])
        self.assertEqual(loaded.record['page_creation']['page_id'], PAGE_ID)

    def test_observed_page_id_before_verification_cannot_be_replaced(self):
        state = self.all_but_verify()
        with self.assertRaises(RegistrationReviewRequired):
            state.remember_page_id('700000000000002')
        self.assertEqual(self.state().record['page_creation']['page_id'], PAGE_ID)
        self.assertIsNone(self.state().record['completed_on'])


def screens():
    public = '''<div role="dialog" aria-label="Create" aria-modal="true"><h2>Which option is best for you?</h2>
      <label><span>Public Page</span><span>Grow as a business, creator or organization.</span>
        <input type="radio" name="kind" id="public" aria-checked="false"></label>
      <label><span>Upgrade your existing profile</span><input type="radio" name="kind" aria-checked="false"></label>
      <button id="public-next">Next</button></div>'''
    intro = '''<div><h2>Create new Page</h2><span>Create a Page to engage new customers and fans</span>
      <button>Back</button><button>Close</button>
      <a href="/policies_center/pages_groups_events">Facebook Page Terms</a>
      <a aria-label="Get started" id="started" href="/pages/creation/">Get started</a></div>'''
    form = '''<div role="main" aria-label="Page creation form"><h1>Create a Page</h1>
      <div role="form" aria-label="Pages"><label>Page name (required)<input id="page-name" type="text" required></label>
      <div role="presentation"><label>Category (required)<span id="selected"></span>
        <input type="search" role="combobox" aria-label="Category (required)" aria-expanded="false" id="category"></label></div>
      <label>Bio (optional)<textarea></textarea></label></div>
      <button aria-label="Create Page" id="submit">Create Page</button></div>
      <ul role="listbox" aria-label="1 suggested searches" hidden id="suggestions"><li role="option" id="brand">Brand</li></ul>'''

    def setup(n, title, info, fields, button):
        return f'''<div role="main" aria-label="Page creation form"><span>Step {n} of 5</span><h1>{title}</h1>
          {info}<div role="form" aria-label="Pages">{fields}</div><button id="{button}">{'Skip' if n == 3 else 'Done' if n == 5 else 'Next'}</button></div>'''
    contact = setup(1, 'Finish setting up your Page',
        f"<div>Success! You've created <span>{NAME}</span>. Now add more details to help people connect with you.</div>",
        '<h2>Contact</h2><h2>Location</h2><h2>Hours</h2><button aria-label="Country code, US+1">Country</button>'
        + ''.join(f'<label>{s}<input type="text"></label>' for s in ('Website', 'Phone number', 'Email', 'Address', 'City/town', 'ZIP code'))
        + ''.join(f'<label>{s}<input type="radio" name="hours" aria-checked="false"></label>' for s in (
            'No hours available', 'Always open', 'Open at selected hours')), 'contact')
    customize = setup(2, 'Customize your Page', '', '''<button>Add profile picture</button><button>Add cover photo</button>
        <button>Add action button</button><input type="file" hidden><input type="file" hidden>''', 'customize')
    whatsapp = setup(3, 'Connect WhatsApp to your Page', '', '''<label>WhatsApp number<input></label>
        <button aria-label="Country code, US+1">Country</button><button disabled>Get code</button>''', 'whatsapp')
    audience = setup(4, 'Build your Page audience', f'<div>Grow <span>{NAME}</span> by inviting your friends to connect with it.</div>',
        '<h2>Add friends later to help grow your Page</h2>', 'audience')
    notifications = setup(5, 'Stay informed about your Page',
        f'<div>Turn on these features to help make the most of <span>{NAME}</span>. You can change them anytime in Settings.</div>',
        '''<input type="checkbox" role="switch" checked aria-checked="true" aria-label="Stay informed about your Page with notifications">
        <input type="checkbox" role="switch" checked aria-checked="true" aria-label="Get marketing and promotional emails about your page">''', 'notifications')
    result = f'''<div role="navigation" aria-label="Page navigation"><h1>Manage Page</h1><h2>{NAME}</h2>
        <a href="/{PAGE_ID}/ad_center/">Ad Center</a></div>
      <div role="main" aria-label="Page profile content"><div><button aria-label="Profile picture actions">Picture</button>
        <button>{NAME}</button><a aria-label="Edit profile" href="/profile.php?id={PAGE_ID}&amp;sk=about">Edit</a></div>
        <div role="tablist"><a role="tab" aria-selected="true" href="/profile.php?id={PAGE_ID}">All</a>
          <a role="tab" aria-selected="false" href="/profile.php?id={PAGE_ID}&amp;sk=about">About</a></div></div>
      <button id="final-avatar" aria-label="Your profile" aria-haspopup="dialog" aria-expanded="false">Avatar</button>
      <div role="dialog" aria-label="Your profile" hidden id="final-menu"><a href="/me/">{NAME}</a><button>See all profiles</button></div>'''
    return {'home': '<main>Feed</main><button id="avatar" aria-label="Your profile" aria-haspopup="dialog" aria-expanded="false">Avatar</button>'
            f'<div role="dialog" aria-label="Your profile" hidden id="menu"><a href="/me/">{NAME}</a><button id="profiles">See all profiles</button></div>',
            'profiles': f'<div><h2>Select profile</h2><button aria-label="Back to previous menu">Back</button><div role="list">'
            f'<div role="listitem"><button aria-label="{NAME}, currently selected">{NAME}</button></div>'
            '<div role="listitem"><button role="button" id="entry">Create Page</button></div></div></div>',
            'public': public, 'intro': intro, 'form': form, 'contact': contact, 'customize': customize,
            'whatsapp': whatsapp, 'audience': audience, 'notifications': notifications, 'result': result}


class PageWorkflowBrowserTests(unittest.TestCase):
    state = PageStateTests.state
    home = PageStateTests.home
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        PageStateTests.setUp(self)
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline'))
        self.page = self.context.new_page()
        self.page.goto('https://www.facebook.com/')
        self.page.set_content('<div id="app"></div>')
        self.page.evaluate('''screens=>{
          window.screens=screens;window.events=[];window.stage='home';
          window.show=s=>{stage=s;document.getElementById('app').innerHTML=screens[s];
            if(s==='form')history.pushState({},'', '/pages/creation/');
            if(s==='result')history.pushState({},'', '/profile.php?id=700000000000001');};show('home');
          document.addEventListener('input',e=>{if(e.target.id==='category'){
            e.target.setAttribute('aria-expanded','true');document.getElementById('suggestions').hidden=false;}});
          document.addEventListener('change',()=>{for(const e of document.querySelectorAll('input[type=radio]'))
            e.setAttribute('aria-checked',String(e.checked));});
          document.addEventListener('click',e=>{const t=e.target.closest('button,a,li[role=option]');if(!t)return;
            e.preventDefault();const id=t.id;if(id)events.push(id);
            if(id==='avatar'){t.setAttribute('aria-expanded','true');document.getElementById('menu').hidden=false;return;}
            if(id==='final-avatar'){t.setAttribute('aria-expanded','true');document.getElementById('final-menu').hidden=false;return;}
            if(id==='brand'){
              document.getElementById('selected').innerHTML='<span role="list" aria-label="Selected values"><div role="listitem">'+
                '<span aria-hidden="true">Brand</span><button aria-label="Remove Brand"><svg width="16" height="16"></svg></button></div></span>';
              const c=document.getElementById('category');c.value='';c.setAttribute('aria-expanded','false');
              document.getElementById('suggestions').hidden=true;return;}
            const next={profiles:'profiles',entry:'public','public-next':'intro',started:'form',submit:'contact',
              contact:'customize',customize:'whatsapp',whatsapp:'audience',audience:'notifications',notifications:'result'};
            if(next[id])show(next[id]);
          });
        }''', screens())
        self.home()

    def run_pages(self):
        return page_workflow.run_page_creation(self.page, NAME, self.state(), timeout_ms=300)

    def submit_log(self):
        path = self.state().path
        log = path.parent / 'page_submissions' / (path.stem + '.jsonl')
        return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]

    def pending_submit(self):
        state = self.state()
        for step in PAGE_STEPS:
            state.mark_page(step, 'attempting')
            if step == 'submit':
                break
            state.mark_page(step)
        self.page.evaluate("show('form')")
        return state

    def new_creation_labels(self):
        # 新版Brand列表/已选结构尚待用户提供；这里继续使用原虚构Brand fixture。
        self.page.evaluate('''()=>{
            screens.form=screens.form.replace('Page name (required)','Page name')
                .replaceAll('Category (required)','Search category')
                .replace('<label>Bio (optional)<textarea></textarea></label>','')
                .replace('aria-label="Create Page"','aria-label="Create a Page"')
                .replace('id="submit">Create Page','id="submit">Create a Page');
        }''')

    def test_new_form_labels_no_bio_and_new_button_observed_in_full_offline_flow(self):
        self.new_creation_labels()
        self.assertEqual(self.run_pages(),PAGE_ID)
        self.assertIn('click_observed',[e['event'] for e in self.submit_log()])
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),1)

    def test_new_form_platform_refusal_handles_absent_bio(self):
        self.new_creation_labels()
        self.refusal_on_submit('Your account is too new to create a Page. Please try again in one hour.')
        self.assertIsNone(self.run_pages())
        self.assertEqual(self.state().record['page_creation']['restriction'],'account_too_new')
        self.assertIsNotNone(self.state().record['completed_on'])

    def test_four_actual_submit_clicks_save_screenshot_then_unavailable(self):
        self.refusal_on_submit('Something went wrong. Please try again later.')
        directory = Path(self.temp.name)/'工作日志'
        budget = {'failed_checks':0}
        with patch.object(page_submit_fallback, 'SCREENSHOT_DIRECTORY', directory):
            for attempt in range(4):
                with page_submit_fallback.page_submission_attempt(attempt,3,budget):
                    if attempt < 3:
                        with self.assertRaises(PageCreationReviewRequired):
                            self.run_pages()
                        self.assertFalse(directory.exists())
                    else:
                        self.assertIsNone(self.run_pages())
            state = self.state()
            progress = state.record['page_creation']
            self.assertEqual(progress['restriction'],page_submit_fallback.EXHAUSTED_REASON)
            self.assertEqual(progress['steps']['submit'],'attempting')
            self.assertIsNone(progress['page_id'])
            self.assertTrue(page_submit_fallback.valid_screenshot_file(progress['screenshot'],digest=state.path.stem))
            self.assertEqual(len(list(directory.glob('*.png'))),1)
            self.assertIsNotNone(state.record['completed_on'])
            self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),4)
            self.assertEqual(budget['click_calls'],4)
            saved = [e for e in self.submit_log() if e['event']=='screenshot_saved']
            self.assertEqual(saved[0]['screenshot'],progress['screenshot'])
            with patch.object(Locator,'click',side_effect=AssertionError('No business replay')), \
                    patch.object(self.page,'screenshot',side_effect=AssertionError('No new screenshot')):
                self.assertIsNone(self.run_pages())
            obj = object.__new__(workflow.Workflow)
            obj.state,obj.name,obj.environment_id,obj.key,obj.op = state,NAME,'offline-env',None,webmail
            result = obj.result('resumed')
            self.assertEqual((result.page_creation_status,result.page_creation_restriction),
                             ('unavailable',page_submit_fallback.EXHAUSTED_REASON))

    def test_precheck_and_other_stage_failures_never_use_screenshot_exception(self):
        state = self.pending_submit()
        with patch.object(self.page,'screenshot',side_effect=AssertionError('Not authorized by this rule')):
            for reason in ('page_submit_prepare','page_submit_precheck','page_submit_checkpoint',
                           'page_submit_recheck','page_submit_observer','page_submit_result_mismatch'):
                with self.subTest(reason=reason), page_submit_fallback.page_submission_attempt(3,3,{'failed_checks':3}):
                    self.assertFalse(page_submit_fallback.finish_exhausted_submission(self.page,state,reason,MagicMock()))
        self.assertIsNone(self.state().record['page_creation']['restriction'])

    def test_visible_step1_or_missing_personal_completion_prevents_fallback(self):
        state = self.pending_submit()
        self.page.evaluate("show('contact')")
        with page_submit_fallback.page_submission_attempt(3,3,{'failed_checks':3}), \
                patch.object(self.page,'screenshot',side_effect=AssertionError('No screenshot')):
            self.assertFalse(page_submit_fallback.finish_exhausted_submission(
                self.page,state,'page_submit_unconfirmed',MagicMock()))
        state.record['steps'].pop('home')
        with page_submit_fallback.page_submission_attempt(3,3,{'failed_checks':3}):
            self.assertFalse(page_submit_fallback.finish_exhausted_submission(
                self.page,state,'page_submit_unconfirmed',MagicMock()))

    def test_screenshot_failure_keeps_original_task_failed(self):
        state = self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.refusal_on_submit('Something went wrong. Please try again later.')
        directory = Path(self.temp.name)/'工作日志'
        with patch.object(page_submit_fallback,'SCREENSHOT_DIRECTORY',directory), \
                page_submit_fallback.page_submission_attempt(3,3,{'failed_checks':3,'click_calls':3}), \
                patch.object(self.page,'screenshot',side_effect=OSError('private-secret')):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason,'page_submit_screenshot')
        self.assertIsNone(self.state().record['page_creation']['restriction'])
        self.assertIsNone(self.state().record['completed_on'])
        self.assertNotIn('private-secret',json.dumps(self.submit_log()))

    def test_missing_submit_checks_cannot_be_replaced_by_other_failures(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.refusal_on_submit('Something went wrong. Please try again later.')
        budget = {'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(3,3,budget), \
                patch.object(self.page,'screenshot',side_effect=AssertionError('Only one submit check')):
            with self.assertRaises(PageCreationReviewRequired):
                self.run_pages()
        self.assertEqual(budget['failed_checks'],1)
        self.assertEqual(budget['click_calls'],1)
        self.assertIsNone(self.state().record['page_creation']['restriction'])

    def test_retry_existing_clicks_ready_original_form_and_finishes(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        # 原页面单次标记也保留；仅显式批量预算允许本步骤重新点击。
        setattr(self.page,'_yunyue_page_creation_submit_attempted',True)
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget):
            self.assertEqual(self.run_pages(),PAGE_ID)
        self.assertEqual(budget['click_calls'],1)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),1)
        self.assertIn('retry_click',[e['event'] for e in self.submit_log()])

    def test_retry_second_click_succeeds_and_no_third_click(self):
        self.page.evaluate('''()=>document.addEventListener('click',e=>{
            if(e.target.id==='submit' && !window.firstSubmit){
                window.firstSubmit=true;e.stopImmediatePropagation();events.push('submit');
            }
        },true)''')
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget):
            with self.assertRaises(PageCreationReviewRequired):
                self.run_pages()
        with page_submit_fallback.page_submission_attempt(1,3,budget):
            self.assertEqual(self.run_pages(),PAGE_ID)
        with page_submit_fallback.page_submission_attempt(2,3,budget):
            self.assertEqual(self.run_pages(),PAGE_ID)
        self.assertEqual(budget['click_calls'],2)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),2)

    def test_retry_existing_step1_continues_without_create_page_click(self):
        self.pending_submit()
        self.page.evaluate("show('contact')")
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget):
            self.assertEqual(self.run_pages(),PAGE_ID)
        self.assertNotIn('submit',self.page.evaluate('events'))
        self.assertNotIn('click_calls',budget)

    def test_retry_existing_platform_refusal_stops_without_click(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.page.evaluate('''()=>{
            const s=document.createElement('span');
            s.textContent='Your account is too new to create a Page. Please try again in one hour.';
            document.body.append(s);
        }''')
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget):
            self.assertIsNone(self.run_pages())
        self.assertNotIn('submit',self.page.evaluate('events'))
        self.assertNotIn('click_calls',budget)
        self.assertEqual(self.state().record['page_creation']['restriction'],'account_too_new')

    def test_click_timeout_is_retried_with_real_click_in_next_attempt(self):
        original=Locator.click
        def blocked(locator,*args,**kwargs):
            if locator.get_attribute('id')=='submit':
                raise PlaywrightTimeoutError('offline intercepts pointer events')
            return original(locator,*args,**kwargs)
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget), patch.object(Locator,'click',blocked):
            with self.assertRaises(PageCreationReviewRequired):
                self.run_pages()
        with page_submit_fallback.page_submission_attempt(1,3,budget):
            self.assertEqual(self.run_pages(),PAGE_ID)
        self.assertEqual(budget['click_calls'],2)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),1)

    def test_low_level_retry_requires_explicit_batch_budget(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        with self.assertRaises(PageCreationReviewRequired), \
                patch.object(Locator,'click',side_effect=AssertionError('No budget')):
            page_workflow.dom.submit_page_creation(self.page,NAME,status='submitting',
                checkpoint=MagicMock(),timeout_ms=300,retry=True)
        self.assertNotIn('submit',self.page.evaluate('events'))

    def test_retry_invalid_form_never_clicks_or_counts_as_attempt(self):
        self.pending_submit()
        budget={'failed_checks':0,'click_calls':3}
        with page_submit_fallback.page_submission_attempt(3,3,budget), \
                patch.object(self.page,'screenshot',side_effect=AssertionError('No screenshot')):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason,'page_submit_precheck')
        self.assertEqual(budget,{'failed_checks':0,'click_calls':3})
        self.assertNotIn('submit',self.page.evaluate('events'))

    def test_readonly_failure_checks_do_not_exhaust_click_budget(self):
        state=self.pending_submit()
        budget={'failed_checks':3,'click_calls':3}
        with page_submit_fallback.page_submission_attempt(3,3,budget), \
                patch.object(self.page,'screenshot',side_effect=AssertionError('No screenshot')):
            self.assertFalse(page_submit_fallback.finish_exhausted_submission(
                self.page,state,'page_submit_unconfirmed',MagicMock()))
        self.assertEqual(budget,{'failed_checks':3,'click_calls':3})

    def test_fallback_terminal_cannot_be_saved_without_valid_screenshot(self):
        state = self.pending_submit()
        with self.assertRaises(RegistrationReviewRequired):
            state.finish_page_unavailable(page_submit_fallback.EXHAUSTED_REASON)
        self.assertIsNone(self.state().record['completed_on'])

    def refusal_on_submit(self, text, *, hidden=False):
        self.page.evaluate('''({text,hidden})=>document.addEventListener('click', e=>{
            if (e.target.id!=='submit') return;
            e.stopImmediatePropagation();events.push('submit');
            const notice=document.createElement('span');notice.textContent=text;notice.hidden=hidden;
            document.body.append(notice);setTimeout(()=>notice.remove(),10);
        },true)''', {'text': text, 'hidden': hidden})

    def test_short_lived_new_account_refusal_finishes_without_page_or_replay(self):
        self.refusal_on_submit('Your account is too new to create a Page. Please try again in one hour.')
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-22'):
            self.assertIsNone(self.run_pages())
        state = self.state()
        self.assertEqual(state.record['page_creation']['restriction'], 'account_too_new')
        self.assertIsNone(state.record['page_creation']['page_id'])
        self.assertEqual(state.page_status('submit'), 'attempting')
        self.assertEqual(state.record['completed_on'], '2026-10-22')
        self.assertIsNone(state.first_unfinished())
        self.page.wait_for_timeout(30)
        with patch.object(Locator, 'click', side_effect=AssertionError('No replay')):
            self.assertIsNone(self.run_pages())
        self.assertEqual(self.state().record['completed_on'], '2026-10-22')
        self.assertEqual(self.page.evaluate('events.filter(x=>x==="submit").length'), 1)
        obj = object.__new__(workflow.Workflow)
        obj.state, obj.name, obj.environment_id, obj.key, obj.op = self.state(), NAME, 'offline-env', None, webmail
        result = obj.run(SimpleNamespace(pages=[]), login=MagicMock(side_effect=AssertionError('No replay')))
        self.assertEqual((result.page_creation_status, result.page_creation_restriction, result.page_id),
                         ('unavailable', 'account_too_new', None))
        self.assertEqual(result.completed_on, '2026-10-22')

    def test_explicit_too_many_pages_refusal_is_same_terminal_sheet_result(self):
        self.refusal_on_submit('Cannot Create Page: You have attempted to create too many Pages recently. Please try again in a few minutes.')
        self.assertIsNone(self.run_pages())
        self.assertEqual(self.state().record['page_creation']['restriction'], 'too_many_pages')
        self.assertIsNone(self.state().record['page_creation']['page_id'])

    def name_location_refusal(self):
        self.page.evaluate('''() => {
            const input=document.getElementById('page-name');
            input.setAttribute('aria-invalid','true');
            input.setAttribute('aria-describedby','name-error');
            const error=document.createElement('div');error.id='name-error';
            error.innerHTML='<span>Pages with generic location names are not allowed. '+
                'The name you have chosen is too similar to Example City, Example Country.</span>';
            input.closest('label').after(error);
            document.getElementById('submit').disabled=true;
        }''')

    def test_generic_location_name_on_resume_finishes_without_another_click(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.name_location_refusal()
        with patch.object(Locator,'click',side_effect=AssertionError('No retry after name refusal')):
            self.assertIsNone(self.run_pages())
            self.assertIsNone(self.run_pages())
        self.assertEqual(self.state().record['page_creation']['restriction'],'generic_location_name')
        self.assertIsNotNone(self.state().record['completed_on'])
        self.assertIsNone(self.state().record['page_creation']['page_id'])
        self.assertIn('platform_generic_location_name',[e['event'] for e in self.submit_log()])

    def test_generic_location_name_before_submit_keeps_accurate_no_click_checkpoint(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        state=self.state()
        progress=state.record['page_creation']
        steps={k:v for k,v in progress['steps'].items() if k!='submit'}
        state._save({**state.record,'page_creation':{**progress,'steps':steps}})
        self.name_location_refusal()
        with patch.object(Locator,'click',side_effect=AssertionError('Disabled submit must not be clicked')):
            self.assertIsNone(self.run_pages())
        loaded=self.state()
        self.assertIsNone(loaded.page_status('submit'))
        self.assertEqual(loaded.record['page_creation']['restriction'],'generic_location_name')
        self.assertIsNotNone(loaded.record['completed_on'])
        self.assertIsNone(loaded.first_unfinished())

    def duplicate_name_refusal(self):
        self.page.evaluate('''name => {
            const input=document.getElementById('page-name');
            input.setAttribute('aria-invalid','true');
            input.setAttribute('aria-describedby','name-error');
            const error=document.createElement('div');error.id='name-error';
            error.textContent='It looks like you already manage a Page named '+name+
                '. Please choose a different name.';
            input.closest('label').after(error);
            document.getElementById('submit').disabled=true;
        }''', NAME)

    def test_duplicate_managed_name_on_resume_finishes_without_click_or_replay(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.duplicate_name_refusal()
        with page_submit_fallback.page_submission_attempt(0,3,{'failed_checks':0}), \
                patch.object(Locator,'click',side_effect=AssertionError('No replay after explicit refusal')):
            self.assertIsNone(self.run_pages())
            self.assertIsNone(self.run_pages())
        loaded=self.state()
        self.assertEqual(loaded.record['page_creation']['restriction'],'already_managed_page_name')
        self.assertEqual(loaded.page_status('submit'),'attempting')
        self.assertIsNone(loaded.page_status('verify'))
        self.assertIsNone(loaded.record['page_creation']['page_id'])
        self.assertIsNotNone(loaded.record['completed_on'])
        self.assertIsNone(loaded.first_unfinished())
        self.assertIn('platform_already_managed_page_name',[e['event'] for e in self.submit_log()])
        self.assertNotIn(NAME,json.dumps(self.submit_log()))
        obj=object.__new__(workflow.Workflow)
        obj.state,obj.name,obj.environment_id,obj.key,obj.op=loaded,NAME,'offline-env',None,webmail
        result=obj.run(SimpleNamespace(pages=[]),login=MagicMock(side_effect=AssertionError('No registration')))
        self.assertEqual((result.page_creation_status,result.page_creation_restriction,result.page_id),
                         ('unavailable','already_managed_page_name',None))

    def test_duplicate_managed_name_before_submit_in_new_form_does_not_fabricate_click(self):
        self.new_creation_labels()
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        state=self.state();progress=state.record['page_creation']
        state._save({**state.record,'page_creation':{**progress,
            'steps':{k:v for k,v in progress['steps'].items() if k!='submit'}}})
        self.duplicate_name_refusal()
        with patch.object(Locator,'click',side_effect=AssertionError('Disabled Create Page must not be clicked')):
            self.assertIsNone(self.run_pages())
        loaded=self.state()
        self.assertIsNone(loaded.page_status('submit'))
        self.assertEqual(loaded.record['page_creation']['restriction'],'already_managed_page_name')
        self.assertIsNotNone(loaded.record['completed_on'])
        self.assertIsNone(loaded.first_unfinished())
        self.assertEqual(self.page.locator('#page-name').input_value(),NAME)

    def test_duplicate_name_requires_exact_message_name_and_associated_visible_invalid_field(self):
        from account_creation.page_restriction import watch_refusal
        for case in ('hidden','unrelated','valid_input','wrong_name','other_error','outside_form','multiple_forms'):
            with self.subTest(case=case):
                self.page.evaluate("show('form')")
                self.page.locator('#page-name').fill(NAME)
                self.duplicate_name_refusal()
                self.page.evaluate('''kind=>{
                    const input=document.getElementById('page-name'),error=document.getElementById('name-error');
                    if(kind==='hidden')error.hidden=true;
                    if(kind==='unrelated')input.removeAttribute('aria-describedby');
                    if(kind==='valid_input')input.setAttribute('aria-invalid','false');
                    if(kind==='wrong_name')error.textContent=error.textContent.replace(input.value,'Another Person');
                    if(kind==='other_error')error.textContent='Please enter a Page name.';
                    if(kind==='outside_form')document.body.append(error);
                    if(kind==='multiple_forms'){
                        const other=document.createElement('div');other.setAttribute('role','main');
                        other.setAttribute('aria-label','Page creation form');other.textContent='Other form';
                        document.getElementById('app').append(other);
                    }
                }''',case)
                with watch_refusal(self.page,recovering=True) as watch:
                    self.assertIsNone(watch.reason())

    def test_duplicate_name_arriving_before_submit_is_observed_and_latched(self):
        from account_creation.page_restriction import watch_refusal
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        with watch_refusal(self.page) as watch:
            self.duplicate_name_refusal()
            watch.wait(300)
            self.page.locator('#name-error').evaluate('e=>e.remove()')
            self.assertEqual(watch.reason(),'already_managed_page_name')

    def test_duplicate_name_for_different_task_cannot_finish(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.duplicate_name_refusal()
        self.page.locator('#page-name').fill('Another Person')
        self.page.locator('#name-error').evaluate("e=>e.textContent=e.textContent.replace('Sample Person','Another Person')")
        with self.assertRaises(PageCreationReviewRequired):
            self.run_pages()
        self.assertIsNone(self.state().record['completed_on'])

    def test_name_refusal_requires_visible_error_associated_with_invalid_input(self):
        from account_creation.page_restriction import watch_refusal
        for case in ('hidden','unrelated','valid_input','other_error'):
            with self.subTest(case=case):
                self.page.evaluate("show('form')")
                self.name_location_refusal()
                self.page.evaluate('''kind=>{
                    const input=document.getElementById('page-name'),error=document.getElementById('name-error');
                    if(kind==='hidden')error.hidden=true;
                    if(kind==='unrelated')input.removeAttribute('aria-describedby');
                    if(kind==='valid_input')input.setAttribute('aria-invalid','false');
                    if(kind==='other_error')error.textContent='Please enter a Page name.';
                }''',case)
                with watch_refusal(self.page,recovering=True) as watch:
                    self.assertIsNone(watch.reason())

    def test_name_refusal_mismatched_task_name_cannot_finish(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.name_location_refusal()
        self.page.locator('#page-name').fill('Another Person')
        with self.assertRaises(PageCreationReviewRequired):
            self.run_pages()
        self.assertIsNone(self.state().record['completed_on'])

    def test_short_lived_too_many_attempts_refusal_stops_click_retries(self):
        self.refusal_on_submit('Cannot create Page: You have made too many attempts to create a Page recently. Please try again later.')
        budget={'failed_checks':0}
        with page_submit_fallback.page_submission_attempt(0,3,budget):
            self.assertIsNone(self.run_pages())
        self.page.wait_for_timeout(30)
        state=self.state()
        self.assertEqual(state.record['page_creation']['restriction'],'too_many_pages')
        self.assertIsNone(state.record['page_creation']['page_id'])
        self.assertIsNotNone(state.record['completed_on'])
        self.assertEqual(budget['click_calls'],1)
        with page_submit_fallback.page_submission_attempt(1,3,budget), \
                patch.object(Locator,'click',side_effect=AssertionError('No retry after refusal')):
            self.assertIsNone(self.run_pages())
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'),1)

    def test_visible_too_many_attempts_refusal_on_resume_prevents_another_click(self):
        self.pending_submit()
        page_workflow.dom.prepare_page_creation_form(self.page,NAME,status='prepared',timeout_ms=300)
        self.page.evaluate('''()=>{
            const s=document.createElement('span');
            s.textContent='Cannot create Page: You have made too many attempts to create a Page recently. Please try again later.';
            document.body.append(s);
        }''')
        with page_submit_fallback.page_submission_attempt(0,3,{'failed_checks':0}), \
                patch.object(Locator,'click',side_effect=AssertionError('No retry after refusal')):
            self.assertIsNone(self.run_pages())
        self.assertEqual(self.state().record['page_creation']['restriction'],'too_many_pages')
        self.assertNotIn('submit',self.page.evaluate('events'))

    def test_hidden_too_many_attempts_refusal_does_not_complete(self):
        self.refusal_on_submit('Cannot create Page: You have made too many attempts to create a Page recently. Please try again later.',hidden=True)
        with self.assertRaises(PageCreationReviewRequired):
            self.run_pages()
        self.assertIsNone(self.state().record['completed_on'])
        self.assertIsNone(self.state().record['page_creation']['restriction'])

    def test_hidden_or_unknown_refusal_does_not_complete_task(self):
        self.refusal_on_submit('Your account is too new to create a Page. Please try again in one hour.', hidden=True)
        with self.assertRaises(PageCreationReviewRequired):
            self.run_pages()
        self.assertIsNone(self.state().record['completed_on'])
        self.assertIsNone(self.state().record['page_creation']['restriction'])

    def test_unknown_platform_error_does_not_allow_number_date_completion(self):
        self.refusal_on_submit('Something went wrong. Please try again later. fixture-private-secret')
        with self.assertRaises(PageCreationReviewRequired) as raised:
            self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_platform_error')
        self.assertIn('platform_creation_error', [e['event'] for e in self.submit_log()])
        self.assertNotIn('fixture-private-secret', json.dumps(self.submit_log()))
        self.assertIsNone(self.state().record['completed_on'])
        self.assertIsNone(self.state().record['page_creation']['restriction'])

    def test_first_short_refusal_survives_later_message_and_watch_is_cleaned(self):
        from account_creation.page_restriction import watch_refusal
        self.page.evaluate('history.replaceState({},"","/pages/creation/")')
        with watch_refusal(self.page) as watch:
            watch.arm()
            self.page.evaluate('''()=>{
                const s=document.createElement('span');document.body.append(s);
                s.textContent='Your account is too new to create a Page. Please try again in one hour.';
                setTimeout(()=>s.textContent='Cannot Create Page: You have attempted to create too many Pages recently. Please try again in a few minutes.',10);
                setTimeout(()=>s.remove(),20);
            }''')
            self.page.wait_for_timeout(40)
            self.assertEqual(watch.reason(), 'account_too_new')
        self.assertFalse(self.page.evaluate('Object.keys(window).some(k=>k.startsWith("_yunyue_page_refusal_"))'))

    def test_real_offline_dom_whole_flow_and_checkpoint_precedes_submit(self):
        original = Locator.click

        def click(locator, *args, **kwargs):
            if locator.get_attribute('id') == 'submit':
                self.assertEqual(self.state().page_status('submit'), 'attempting')
                self.assertIsNone(self.state().record['completed_on'])
            return original(locator, *args, **kwargs)

        with patch.object(Locator, 'click', click), patch('account_creation.workflow_state.beijing_today', return_value='2026-10-22'):
            self.assertEqual(self.run_pages(), PAGE_ID)
        self.assertEqual(self.state().record['completed_on'], '2026-10-22')
        self.assertEqual(self.state().page_status('verify'), 'done')
        events = self.page.evaluate('events')
        self.assertEqual(events.count('submit'), 1)
        self.assertEqual(events.count('notifications'), 1)
        self.assertEqual(self.page.evaluate('stage'), 'result')
        with patch('account_creation.workflow_state.beijing_today') as clock:
            self.assertEqual(self.run_pages(), PAGE_ID)
        clock.assert_not_called()
        self.assertEqual(self.page.evaluate('events'), events)

    def test_delivered_create_crash_resumes_without_resubmitting(self):
        original = Locator.click

        def crash(locator, *args, **kwargs):
            name = locator.get_attribute('id')
            original(locator, *args, **kwargs)
            if name == 'submit':
                raise PlaywrightTimeoutError('offline delivered submit')

        with patch.object(Locator, 'click', crash):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_click_uncertain')
        self.assertIn('click_observed', [e['event'] for e in self.submit_log()])
        self.assertEqual(self.state().page_status('submit'), 'attempting')
        self.assertIsNone(self.state().record['completed_on'])
        self.assertEqual(self.run_pages(), PAGE_ID)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 1)

    def test_unconfirmed_create_never_clicks_again_after_reload(self):
        original = Locator.click

        def crash(locator, *args, **kwargs):
            if locator.get_attribute('id') == 'submit':
                raise PlaywrightTimeoutError('offline intercepts pointer events fixture-private-secret')
            return original(locator, *args, **kwargs)

        with patch.object(Locator, 'click', crash):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_click_unobserved')
        self.assertIn('click_not_observed', [e['event'] for e in self.submit_log()])
        self.assertIn('click_obscured', [e['event'] for e in self.submit_log()])
        self.assertNotIn('fixture-private-secret', json.dumps(self.submit_log()))
        with self.assertRaises(PageCreationReviewRequired) as resumed:
            self.run_pages()
        self.assertEqual(resumed.exception.diagnostic.reason, 'page_submit_click_unobserved')
        self.assertIn('resume_check', [e['event'] for e in self.submit_log()])
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 0)
        self.assertEqual(self.state().page_status('submit'), 'attempting')

    def test_click_returned_without_step1_has_separate_persistent_diagnostic(self):
        original = page_workflow.dom.submit_page_creation
        def stalled(page, *args, **kwargs):
            page.get_by_role('button', name='Create Page', exact=True).evaluate('''e=>{
                e.addEventListener('click',ev=>{events.push('submit');ev.stopPropagation();});
            }''')
            return original(page, *args, **kwargs)
        with patch.object(page_workflow.dom, 'submit_page_creation', stalled):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_no_transition')
        events = [e['event'] for e in self.submit_log()]
        self.assertIn('click_returned', events)
        self.assertIn('click_observed', events)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 1)
        with self.assertRaises(PageCreationReviewRequired) as resumed:
            self.run_pages()
        self.assertEqual(resumed.exception.diagnostic.reason, 'page_submit_no_transition')
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 1)

    def test_legacy_submit_attempt_does_not_invent_click_history(self):
        state = self.state()
        for step in PAGE_STEPS:
            if step == 'submit':
                state.mark_page(step, 'attempting')
                break
            state.mark_page(step, 'attempting')
            state.mark_page(step)
        self.page.evaluate("show('form')")
        with self.assertRaises(PageCreationReviewRequired) as raised:
            self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_unconfirmed')
        events = [e['event'] for e in self.submit_log()]
        self.assertEqual(events, ['resume_check', 'waiting', 'failed'])
        self.assertEqual(self.page.evaluate('events'), [])

    def test_observer_initialization_failure_is_logged_before_any_submit(self):
        with patch.object(page_workflow, 'watch_refusal', side_effect=PlaywrightTimeoutError('private-secret')):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_observer')
        self.assertIn('observer_failed', [e['event'] for e in self.submit_log()])
        self.assertNotIn('click_started', [e['event'] for e in self.submit_log()])
        self.assertIsNone(self.state().page_status('submit'))

    def test_lost_click_observation_is_uncertain_not_a_claim_of_no_click(self):
        original = Locator.click
        def lost(locator, *args, **kwargs):
            submit = locator.get_attribute('id') == 'submit'
            original(locator, *args, **kwargs)
            if submit:
                self.page.evaluate("Object.keys(window).filter(k=>k.startsWith('_yunyue_page_refusal_')).forEach(k=>delete window[k])")
                raise PlaywrightTimeoutError('offline lost observation')
        with patch.object(Locator, 'click', lost):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_click_uncertain')
        self.assertIn('click_unknown', [e['event'] for e in self.submit_log()])
        self.assertNotIn('click_not_observed', [e['event'] for e in self.submit_log()])
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="submit").length'), 1)

    def test_submit_result_save_failure_is_distinct_from_failed_page_check(self):
        original = WorkflowState.mark_page
        def fail_save(state, step, status='done'):
            if step == 'submit' and status == 'done':
                raise RegistrationReviewRequired('offline result save failed')
            return original(state, step, status)
        with patch.object(WorkflowState, 'mark_page', fail_save):
            with self.assertRaises(PageCreationReviewRequired) as raised:
                self.run_pages()
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_result_save')
        events = [e['event'] for e in self.submit_log()]
        self.assertIn('result_evidence_passed', events)
        self.assertIn('result_save_failed', events)
        self.assertNotIn('result_check_failed', events)

    def test_done_delivery_crash_and_final_avatar_crash_are_read_only_on_resume(self):
        original = Locator.click
        for stop in ('notifications', 'final-avatar'):
            def crash(locator, *args, **kwargs):
                name = locator.get_attribute('id')
                original(locator, *args, **kwargs)
                if name == stop:
                    raise PlaywrightTimeoutError('offline delivered final action')

            with patch.object(Locator, 'click', crash):
                with self.assertRaises(PageCreationReviewRequired):
                    self.run_pages()
            self.assertIsNone(self.state().record['completed_on'])
        self.assertEqual(self.run_pages(), PAGE_ID)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="notifications").length'), 1)
        self.assertEqual(self.page.evaluate('events.filter(e=>e==="final-avatar").length'), 1)

    def test_done_attempting_resumes_button_edit_and_posts_without_replaying_done(self):
        state = self.state()
        for step in PAGE_STEPS[:-1]:
            state.mark_page(step, 'attempting')
            if step != 'notifications':
                state.mark_page(step)
        self.page.evaluate('''()=>{
            show('result');
            const edit=document.querySelector('[aria-label="Edit profile"]');
            const b=document.createElement('div');b.setAttribute('role','button');
            b.setAttribute('aria-label','Edit profile');b.textContent='Edit';edit.replaceWith(b);
            const main=document.querySelector('[aria-label="Page profile content"]');
            const name=main.querySelector('button:not([aria-label])');
            const h=document.createElement('h1');h.textContent=name.textContent;name.replaceWith(h);
            main.querySelector('[role="tab"]').textContent='Posts';
        }''')
        self.assertEqual(self.run_pages(), PAGE_ID)
        self.assertEqual(self.page.evaluate('events'), ['final-avatar'])
        self.assertEqual(self.state().page_status('verify'), 'done')
        self.assertIsNotNone(self.state().record['completed_on'])

    def test_actual_workflow_resume_uses_pages_without_registration_images_or_2fa(self):
        obj = object.__new__(workflow.Workflow)
        obj.state, obj.name, obj.environment_id, obj.key, obj.op = self.state(), NAME, 'offline-env', None, webmail
        obj.prepare_images = MagicMock(side_effect=AssertionError('No images on Page resume'))
        obj._recover_registration = MagicMock(side_effect=AssertionError('No registration recovery'))
        with patch.object(workflow, 'run_page_creation', wraps=lambda p,n,s: page_workflow.run_page_creation(p,n,s,timeout_ms=300)):
            result = obj.run(self.context, login=MagicMock(side_effect=AssertionError('No mail login')))
        self.assertEqual(result.page_id, PAGE_ID)
        self.assertEqual(result.page_creation_status, 'verified')
        self.assertTrue(result.page_creation_required)
        self.assertEqual(result.status, 'resumed')

    def test_completed_workflow_returns_saved_id_date_even_without_browser_page(self):
        self.run_pages()
        obj = object.__new__(workflow.Workflow)
        obj.state, obj.name, obj.environment_id, obj.key, obj.op = self.state(), NAME, 'offline-env', None, webmail
        with patch.object(workflow, 'run_page_creation', side_effect=AssertionError('No repeat business')):
            result = obj.run(SimpleNamespace(pages=[]), login=MagicMock())
        self.assertEqual(result.page_id, PAGE_ID)

    def test_actual_home_finish_runs_page_creation_before_completion_date(self):
        state = WorkflowState('offline-env', 'a' * 64, directory=Path(self.temp.name) / 'before-home',
                              require_page_creation=True)
        state.metadata('key_digest', 'b' * 64)
        for step in STEPS[:-1]:
            state.mark(step)
        obj = object.__new__(workflow.Workflow)
        obj.state, obj.name, obj.environment_id, obj.key, obj.op = state, NAME, 'offline-env', None, webmail
        obj._remember_password = MagicMock()
        obj._confirm_home = MagicMock()

        def pages(page, name, current):
            self.assertEqual(current.status('home'), 'done')
            self.assertIsNone(current.record['completed_on'])
            return page_workflow.run_page_creation(page, name, current, timeout_ms=300)

        with patch.object(workflow, 'run_page_creation', wraps=pages):
            result = obj._finish(self.page, 'logged_in')
        obj._confirm_home.assert_called_once()
        self.assertEqual(result.page_id, PAGE_ID)
        self.assertIsNotNone(result.completed_on)

    def test_missing_or_multiple_resume_pages_never_reopen_creation(self):
        obj = object.__new__(workflow.Workflow)
        obj.state, obj.name = self.state(), NAME
        with patch.object(workflow, 'run_page_creation', side_effect=AssertionError('No guessed page')):
            for pages in ([], [self.page, self.page]):
                with self.subTest(count=len(pages)):
                    with self.assertRaises(RegistrationReviewRequired):
                        obj.run(SimpleNamespace(pages=pages), login=MagicMock())

    def test_production_workflow_constructor_requires_public_page(self):
        registration = SimpleNamespace(record={'identity': 'a' * 64, 'status': 'profile_home_opened'})
        data = SimpleNamespace(first_name='Sample', last_name='Person')
        with patch.object(workflow, 'WorkflowState', return_value=self.state()) as factory:
            workflow.Workflow('offline-env', registration, data, MagicMock(), MagicMock(), webmail,
                              base_url='http://127.0.0.1:50325', api_key=None)
        factory.assert_called_once_with('offline-env', 'a' * 64, require_page_creation=True)

    def test_pending_final_avatar_cannot_be_replayed_in_new_worker(self):
        original = Locator.click

        def crash(locator, *args, **kwargs):
            if locator.get_attribute('id') == 'final-avatar':
                raise PlaywrightTimeoutError('offline unconfirmed final avatar')
            return original(locator, *args, **kwargs)

        with patch.object(Locator, 'click', crash):
            with self.assertRaises(PageCreationReviewRequired):
                self.run_pages()
        self.assertEqual(self.state().record['page_creation']['page_id'], PAGE_ID)
        self.assertEqual(self.state().page_status('verify'), 'attempting')
        delattr(self.page, '_yunyue_page_creation_result_avatar_attempted')
        with patch.object(Locator, 'click', side_effect=AssertionError('No replay in another worker')):
            with self.assertRaises(PageCreationReviewRequired):
                self.run_pages()
        self.assertIsNone(self.state().record['completed_on'])


if __name__ == '__main__':
    unittest.main()
