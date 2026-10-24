"""断点续跑：真实离线页面、临时检查点；不访问真实服务或图片目录。"""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from account_creation import registration as reg, webmail, workflow as flow
from account_creation import security_navigation as security, settings_navigation as settings, totp_code, totp_done
from account_creation import return_home as home_nav
from account_creation.workflow_state import WorkflowState, STEPS, digest
from tests.test_account_creation_remember_password import CARD


CONFIG = {'full_name': 'Example Surname', 'remark': 'example@example.test', 'email_password': 'fake-password'}
KEY = base64.b32encode(b'12345678901234567890').decode('ascii')
DESCRIPTION = "We'll ask for a code from this authentication app to confirm it's you when logging in from an unrecognized device."


class WorkflowStateTests(unittest.TestCase):
    def test_renamed_resume_requires_submitted_checkpoint_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reg.RegistrationState('fictional-env', directory)
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.prepare(CONFIG, resume=True, require_submitted=True)
            self.assertFalse(state.path.exists())
            state.prepare(CONFIG)
            before = state.path.read_bytes()
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.prepare(CONFIG, resume=True, require_submitted=True)
            self.assertEqual(state.path.read_bytes(), before)
            state.checkpoint('submitting')
            before = state.path.read_bytes()
            state.prepare(CONFIG, resume=True, require_submitted=True)
            self.assertEqual(state.path.read_bytes(), before)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def state(self):
        return WorkflowState('fake-environment', 'a' * 64, directory=self.temp.name)

    def test_roundtrip_and_no_credentials_or_urls(self):
        state = self.state()
        for step in STEPS:
            if step == 'remark':
                state.metadata('key_digest', digest(KEY))
            state.mark(step, 'attempting')
            state.mark(step)
        loaded = self.state()
        self.assertIsNone(loaded.first_unfinished())
        text = loaded.path.read_text()
        for secret in (*CONFIG.values(), KEY, 'https://'):
            self.assertNotIn(secret, text)

    def test_corrupt_unknown_out_of_order_and_wrong_identity_stop(self):
        state = self.state()
        state.mark('profile')
        record = state.record
        for damaged in ('broken', {**record, 'version': True}, {**record, 'identity': 'b' * 64},
                        {**record, 'steps': {'home': 'done'}}, {**record, 'steps': {'profile': 'invalid'}},
                        {**record, 'meta': {'key_digest': KEY}}):
            state.path.write_text(damaged if isinstance(damaged, str) else json.dumps(damaged))
            with self.assertRaises(reg.RegistrationReviewRequired):
                self.state()

    def test_no_backward_or_out_of_order_marks(self):
        state = self.state()
        with self.assertRaises(reg.RegistrationReviewRequired):
            state.mark('cover')
        state.mark('profile')
        with self.assertRaises(reg.RegistrationReviewRequired):
            state.mark('profile', 'attempting')

    def test_failed_atomic_write_preserves_old_record(self):
        state = self.state()
        state.mark('profile')
        with patch.object(flow.WorkflowState._save.__globals__['os'], 'replace', side_effect=OSError('fake')):
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.mark('avatar', 'attempting')
        self.assertIsNone(self.state().status('avatar'))

    def test_registration_resume_keeps_submit_blocked(self):
        for status in ('submitting', 'submitted_needs_review', 'profile_home_opened'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                state = reg.RegistrationState('fake-env', directory)
                state.prepare(CONFIG)
                state.checkpoint('submitting')
                if status != 'submitting':
                    state.checkpoint('submitted_needs_review')
                if status == 'profile_home_opened':
                    state.checkpoint(status)
                other = reg.RegistrationState('fake-env', directory)
                other.prepare(CONFIG, resume=True)
                with self.assertRaises(reg.RegistrationReviewRequired):
                    other.checkpoint('submitting')
                other.confirm_existing_profile()
                self.assertEqual(other.record['status'], 'profile_home_opened')
                with self.assertRaises(reg.RegistrationError):
                    reg.RegistrationState('fake-env', directory).prepare({**CONFIG, 'full_name': 'Other Surname'}, resume=True)

    def test_optional_remember_password_roundtrip_and_old_record_compatibility(self):
        state = self.state()
        state.mark('profile')
        old = dict(state.record)
        del old['optional']
        state.path.write_text(json.dumps(old))
        state = self.state()
        self.assertIsNone(state.optional_status('remember_password'))
        state.mark_optional('remember_password', 'attempting')
        self.assertEqual(self.state().optional_status('remember_password'), 'attempting')
        state.mark_optional('remember_password', 'done')
        self.assertEqual(self.state().optional_status('remember_password'), 'done')
        self.assertEqual(self.state().status('profile'), 'done')
        with self.assertRaises(reg.RegistrationReviewRequired):
            state.mark_optional('remember_password', 'attempting')

    def test_unknown_or_corrupt_optional_state_stops_without_reset(self):
        state = self.state()
        state.mark('profile')
        for value in (None, [], {'other': 'done'}, {'remember_password': 'invalid'}):
            state.path.write_text(json.dumps({**state.record, 'optional': value}))
            with self.assertRaises(reg.RegistrationReviewRequired):
                self.state()

    def test_password_skipped_roundtrip_keeps_order_and_cannot_be_replayed(self):
        state = self.state()
        for step in STEPS[:STEPS.index('password')]:
            state.mark(step)
        state.mark('password', 'skipped')
        self.assertEqual(self.state().status('password'), 'skipped')
        self.assertEqual(self.state().first_unfinished(), 'method')
        state.mark('method', 'attempting')
        self.assertEqual(self.state().status('method'), 'attempting')
        for status in ('attempting', 'done'):
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.mark('password', status)

    def test_skip_is_only_valid_for_password_after_prior_steps(self):
        state = self.state()
        for step in ('profile', 'account', 'password', 'method'):
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.mark(step, 'skipped')
        state.mark('profile')
        state.path.write_text(json.dumps({**state.record, 'steps': {'profile': 'skipped'}}))
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.state()

    def test_late_reauth_state_requires_pending_next_and_roundtrips(self):
        state = self.state()
        with self.assertRaises(reg.RegistrationReviewRequired):
            state.mark_optional('totp_reauth', 'attempting')
        state.path.write_text(json.dumps({**state.record, 'optional': {'totp_reauth': 'attempting'}}))
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.state()
        state.path.unlink()
        state = self.state()
        state.metadata('key_digest', digest(KEY))
        for step in STEPS[:STEPS.index('next')]:
            state.mark(step)
        state.mark('next', 'attempting')
        state.mark_optional('totp_reauth', 'attempting')
        self.assertEqual(self.state().optional_status('totp_reauth'), 'attempting')
        state.mark_optional('totp_reauth', 'done')
        self.assertEqual(self.state().optional_status('totp_reauth'), 'done')
        with self.assertRaises(reg.RegistrationReviewRequired):
            state.mark_optional('totp_reauth', 'attempting')


class WorkflowPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', self.route)
        self.calls = {}
        self.fail_after = None
        self.failed = False
        self.remark = 'example@example.test|fake-password|'
        self.reject_code = False
        self.sidebar_settings = False
        self.new_center_card = False
        self.entry_delay_ms = 0
        self.entry_skeleton = False
        self.entry_never = False
        self.retain_center_panels = False
        self.password_optional = False
        self.method_identity = True
        self.account_transition_delay_ms = 0
        self.late_password = False
        self.hold_reauth = False
        self.initial_password_prompt = False
        self.hold_initial_password = False
        self.display_name = CONFIG['full_name']
        # 原生通知由独立门禁测试覆盖；本组只测试注册/图片/2FA断点。
        notification_gate = patch.object(flow, 'ensure_facebook_notifications_ready', return_value='ready')
        notification_gate.start()
        self.addCleanup(notification_gate.stop)
        remark_read = patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark)
        remark_read.start()
        self.addCleanup(remark_read.stop)
        transport = patch.object(flow.AdsPowerRemarkClient, '_remark_request',
                                 side_effect=AssertionError('offline workflow forbids HTTP'))
        transport.start()
        self.addCleanup(transport.stop)

    def route(self, route):
        url = route.request.url
        if 'accountscenter.facebook.com' in url:
            body = self.center_html()
        elif '/settings' in url:
            body = ('''<div role="navigation" aria-label="Navigation within settings"><h1>Settings &amp; privacy</h1>
              <a href="https://accountscenter.facebook.com/">Accounts Center</a></div>
              <main aria-label="Settings"><h2>Find the setting you need</h2><input aria-label="Settings search input box"></main>'''
              if self.sidebar_settings else '''<main><h1>Settings</h1><a href="https://accountscenter.facebook.com/">Accounts Center</a></main>''')
            if self.new_center_card:
                body = body.replace('<a href="https://accountscenter.facebook.com/">',
                                    '<a aria-label="See more in Accounts Center" href="https://accountscenter.facebook.com/">')
            body += '''<a aria-label="Home" href="/">Home</a>
              <button aria-label="Your profile" aria-expanded="false" onclick="const opened=this.getAttribute('aria-expanded')==='true';
                this.setAttribute('aria-expanded',String(!opened));document.querySelector('#identity').hidden=opened">Profile</button>
              <a id="identity" href="/me/" hidden>Example Surname</a>'''
        else:
            body = '''<main><h1>Feed</h1></main><a aria-label="Home" href="/">Home</a>
              <button aria-label="Your profile" aria-expanded="false" onclick="const opened=this.getAttribute('aria-expanded')==='true';
                this.setAttribute('aria-expanded',String(!opened));document.querySelector('#identity').hidden=opened">Profile</button>
              <a id="identity" href="/me/" hidden>Example Surname</a>'''
        route.fulfill(status=200, content_type='text/html; charset=utf-8', body=body.replace(CONFIG['full_name'], self.display_name))

    def center_html(self):
        # 模态窗口遵循用户提供的结构；真实函数负责校验、回调及点击。
        return r'''<a href="/password_and_security/">Password and security</a>
        <button onclick="enterAccount()">Two-factor authentication</button>
        <button aria-label="Back to Facebook Settings" onclick="location.href='https://www.facebook.com/settings'">Back</button>
        <div id="surface"></div><script>
        const identity='<span>Example Surname • Facebook</span>';
        const description=DESCRIPTION_PLACEHOLDER;
        function enterAccount(){
          window.entryPresses=(window.entryPresses||0)+1;
          history.replaceState({},'', '/password_and_security/two_factor');
          if(NEVER_PLACEHOLDER)return;
          if(SKELETON_PLACEHOLDER)document.querySelector('#surface').innerHTML='<div role="dialog" aria-modal="true" aria-label="Two factor"></div>';
          setTimeout(()=>render('account'), DELAY_PLACEHOLDER);
        }
        function chooseAccount(){
          const go=()=>{if(INITIAL_PASSWORD_PROMPT && !OPTIONAL_PASSWORD_PLACEHOLDER)showInitialPassword();
            else render(OPTIONAL_PASSWORD_PLACEHOLDER ? 'method' : 'password');};
          if(ACCOUNT_TRANSITION_MS)setTimeout(go,ACCOUNT_TRANSITION_MS);else go();
        }
        function showInitialPassword(){
          document.querySelector('#surface').setAttribute('aria-hidden','true');
          document.querySelector('#surface').insertAdjacentHTML('afterend', '<div id="initial-password" role="dialog" aria-modal="true"><h2>Please re-enter your password</h2><p>For your security, please re-enter your password to continue</p><label for="initial-pw">Password</label><input id="initial-pw" type="password"><div role="button" tabindex="0" onclick="finishInitialPassword()">Continue</div></div>');
        }
        function finishInitialPassword(){
          window.initialPasswordPresses=(window.initialPasswordPresses||0)+1;
          window.initialPasswordCorrect=document.querySelector('#initial-pw').value==='fake-password';
          if(HOLD_INITIAL_PASSWORD)return;
          document.querySelector('#initial-password').remove();
          document.querySelector('#surface').removeAttribute('aria-hidden');render('method');
        }
        function content(stage){let text='';
          if(stage==='account') text='<h2>Two-factor authentication</h2><p>Choose an account to set up two-factor authentication.</p><button onclick="chooseAccount()"><span>Example Surname</span><span>Facebook</span></button>';
          if(stage==='password') text=identity+'<label for="pw">Password</label><input id="pw" type="password"><button onclick="render(\'method\')">Continue</button>';
          if(stage==='method') text=(METHOD_IDENTITY_PLACEHOLDER ? identity : '')+'<h2>Help protect your account</h2><h2>Choose how to confirm it\'s you</h2><label><input type="radio" name="twoFactorMethod" value="TOTP" checked>Authentication app</label><button onclick="render(\'setup\')">Continue</button>';
          if(stage==='setup') text=identity+'<h2>Instructions for setup</h2><div><div><span>KEY_PLACEHOLDER</span></div><div><span><div role="button">Copy key</div></span></div></div><button onclick="render(\'code\')">Enter code</button>';
          if(stage==='code') text=identity+'<h2>Get your code from your authentication app</h2><p>Enter the 6-digit code generated by your authentication app.</p><label for="otp">Enter code</label><input id="otp" type="text" maxlength="6" value="" oninput="this.setAttribute(\'aria-invalid\',\'false\')"><button onclick="afterNext()">Next</button>';
          if(stage==='success') text=identity+'<h2>Two-factor authentication is on</h2><p>'+description+'</p><button onclick="document.querySelector(\'#surface\').innerHTML=\'\'">Done</button>';
          return text;
        }
        function afterNext(){
          if(!LATE_PASSWORD_PLACEHOLDER){render('success');return;}
          document.querySelector('#otp').setAttribute('aria-busy','true');
          [...document.querySelectorAll('#surface button')].find(e=>e.textContent==='Next').disabled=true;
          document.querySelector('#surface').setAttribute('aria-hidden','true');
          document.querySelector('#surface').insertAdjacentHTML('afterend', '<div id="reauth" role="dialog" aria-modal="true"><h2>Please re-enter your password</h2><p>For your security, please re-enter your password to continue</p><label for="late-pw">Password</label><input id="late-pw" type="password"><button onclick="finishReauth()">Continue</button></div>');
        }
        function finishReauth(){
          window.reauthPresses=(window.reauthPresses||0)+1;
          window.reauthPasswordCorrect=document.querySelector('#late-pw').value==='fake-password';
          if(HOLD_REAUTH_PLACEHOLDER)return;
          document.querySelector('#reauth').remove();document.querySelector('#surface').removeAttribute('aria-hidden');render('success');
        }
        function render(stage){
          const stages=['account','password','method','setup','code','success'];
          const text=RETAIN_PLACEHOLDER ? stages.map(s=>'<div data-stage="'+s+'" aria-hidden="'+String(s!==stage)+'"'
            +(s===stage ? '' : ' style="position:absolute;transform:translateX(-200%);opacity:0;pointer-events:none"')
            +'>'+content(s)+'</div>').join('') : '<div aria-hidden="false">'+content(stage)+'</div>';
          document.querySelector('#surface').innerHTML='<div role="dialog" aria-modal="true" aria-label="Two factor">'+text+'</div>';
        }</script>'''.replace('KEY_PLACEHOLDER', KEY).replace('DESCRIPTION_PLACEHOLDER', json.dumps(DESCRIPTION)).replace(
            'DELAY_PLACEHOLDER', str(self.entry_delay_ms)).replace('SKELETON_PLACEHOLDER', json.dumps(self.entry_skeleton)).replace(
            'NEVER_PLACEHOLDER', json.dumps(self.entry_never)).replace('RETAIN_PLACEHOLDER', json.dumps(self.retain_center_panels)).replace(
            'OPTIONAL_PASSWORD_PLACEHOLDER', json.dumps(self.password_optional)).replace(
            'METHOD_IDENTITY_PLACEHOLDER', json.dumps(self.method_identity)).replace('ACCOUNT_TRANSITION_MS', str(self.account_transition_delay_ms)).replace(
            'LATE_PASSWORD_PLACEHOLDER', json.dumps(self.late_password)).replace('HOLD_REAUTH_PLACEHOLDER', json.dumps(self.hold_reauth)).replace(
            'INITIAL_PASSWORD_PROMPT', json.dumps(self.initial_password_prompt)).replace('HOLD_INITIAL_PASSWORD', json.dumps(self.hold_initial_password))

    def count(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1

    def crash(self, name):
        if self.fail_after == name and not self.failed:
            self.failed = True
            raise PlaywrightError('offline crash after request')

    def op(self):
        op = SimpleNamespace(**{name: getattr(webmail, name) for name in (
            'WebmailLoginResult', 'open_own_profile', 'fill_totp_setup_code',
            'click_totp_setup_done', 'return_to_facebook_home', 'read_totp_setup_key')})
        def invite(page, **options):
            self.count('invite')
            page.goto('https://www.facebook.com/chinabusinesses/userprofile/?token=fake&id=1')
            page.set_content('''<label>First name<input id="first"></label><label>Last name<input></label>
              <label>Email<input value="example@example.test"></label><label>Password<input type="password"></label>
              <label><input type="radio" name="gender">Custom</label><label>Birthday<input type="date"></label>
              <button onclick="history.pushState({},'', '/welcome');document.body.innerHTML='<button aria-label=&quot;Your profile&quot;>Created</button>'">Submit</button>''')
            return page
        op.open_profile_invitation = invite
        def submit(page, data, checkpoint):
            self.count('submit')
            result = reg.fill_and_submit_profile(page, data, checkpoint, timeout_ms=1000)
            self.crash('submit')
            return result
        op.fill_and_submit_profile = submit
        def profile(page, name):
            self.count('profile')
            if page.url.endswith('/welcome'):
                page.evaluate("history.pushState({},'', '/example-profile')")
                page.set_content('<h1>Example Surname</h1><button aria-label="Profile picture actions">Photo</button>')
                return 'opened'
            # 恢复注册点击结果需真实本人主页标志；创建页不能充当成功。
            return webmail.open_own_profile(page, name, timeout_ms=300)
        op.open_own_profile = profile
        for name, field in (('avatar', 'upload_and_save_profile_picture'), ('cover', 'upload_and_save_cover')):
            def picture(*args, _name=name):
                self.count(_name)
                self.crash(_name)
                return 'saved'
            setattr(op, field, picture)
        def settings(page):
            self.count('settings')
            page.goto('https://www.facebook.com/settings')
            self.crash('settings')
            return 'opened'
        op.open_settings_page = settings
        for name, fn, field in (
                ('entry', security.click_two_factor_entry, 'click_two_factor_entry'),
                ('account', security.select_two_factor_account, 'select_two_factor_account'),
                ('password', security.confirm_two_factor_password, 'confirm_two_factor_password'),
                ('method', security.select_authentication_app_method, 'select_authentication_app_method'),
                ('next', totp_code.click_totp_code_next, 'click_totp_code_next'),
                ('done', totp_done.click_totp_setup_done, 'click_totp_setup_done')):
            def invoke(*args, _name=name, _fn=fn, **kwargs):
                self.count(_name)
                value = _fn(*args, timeout_ms=1000, **kwargs)
                self.crash(_name)
                return value
            setattr(op, field, invoke)
        def remark(env, key, *, before_write, **kwargs):
            self.count('remark')
            from account_creation.profile_remark import append_totp_key
            expected = append_totp_key(self.remark, key)
            before_write(expected)
            self.remark = expected
            self.crash('remark')
            return 'verified'
        op.save_totp_key_to_remark = remark
        return op

    def runner(self, *, current_profile_name=None):
        reg_state = reg.RegistrationState('fake-env', Path(self.temp.name) / 'registration')
        data = reg_state.prepare(CONFIG, resume=True)
        state = WorkflowState('fake-env', reg_state.record['identity'], directory=Path(self.temp.name) / 'flow')
        return flow.Workflow('fake-env', reg_state, data, MagicMock(), MagicMock(), self.op(),
                             base_url='http://127.0.0.1:50325', api_key=None, state=state, current_profile_name=current_profile_name)

    def test_renamed_profile_resumes_original_submission_and_checks_new_name_through_home(self):
        runner = self.runner()
        runner.registration.checkpoint('submitting')
        runner.registration.checkpoint('submitted_needs_review')
        original_identity = runner.registration.record['identity']
        self.display_name = 'Renamed Person'
        page = self.context.new_page()
        page.goto('https://www.facebook.com/renamed-profile')
        page.set_content('<h1>Renamed Person</h1><button aria-label="Profile picture actions">Photo</button>')
        renamed = self.runner(current_profile_name='Renamed Person')
        login = MagicMock(side_effect=AssertionError('should not log in again'))
        with patch.object(totp_code.time, 'time', return_value=60):
            result = renamed.run(self.context, login=login)
        self.assertEqual(result.facebook_home_status, 'opened')
        self.assertEqual(renamed.registration.record['identity'], original_identity)
        self.assertEqual(renamed.state.record['identity'], original_identity)
        self.assertEqual(renamed.name, 'Renamed Person')
        self.assertEqual(renamed.data.first_name, 'Example')
        self.assertNotIn('submit', self.calls)
        self.assertNotIn('invite', self.calls)
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.calls['done'], 1)
        self.assertNotIn('Renamed', renamed.registration.path.read_text(encoding='utf-8'))
        self.assertNotIn('Renamed', renamed.state.path.read_text(encoding='utf-8'))
        login.assert_not_called()

    def test_renamed_profile_rejects_unsubmitted_task_and_wrong_visible_account(self):
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.runner(current_profile_name='Renamed Person')
        runner = self.runner()
        runner.registration.checkpoint('submitting')
        page = self.context.new_page()
        page.goto('https://www.facebook.com/example-profile')
        page.set_content('<h1>Example Surname</h1><button aria-label="Profile picture actions">Photo</button>')
        renamed = self.runner(current_profile_name='Renamed Person')
        renamed.op.open_own_profile = MagicMock(side_effect=reg.RegistrationReviewRequired('visible name mismatch'))
        with self.assertRaises(reg.RegistrationReviewRequired):
            renamed.run(self.context, login=MagicMock())
        self.assertEqual(renamed.registration.record['status'], 'submitting')
        self.assertNotIn('submit', self.calls)
        self.assertNotIn('avatar', self.calls)

    def run_flow(self):
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=60):
            return self.runner().run(self.context, login=lambda p: 'logged_in')

    def restart(self):
        # 模拟进程重启后新的Playwright包装对象，网页及持久化进度保持。
        for page in self.context.pages:
            for key in list(vars(page)):
                if key.startswith('_yunyue_'):
                    delattr(page, key)

    def test_late_password_after_skipped_initial_password_completes_once(self):
        self.password_optional = True
        self.late_password = True
        self.run_flow()
        state = self.runner().state
        self.assertEqual(state.status('password'), 'skipped')
        self.assertEqual(state.optional_status('totp_reauth'), 'done')
        self.assertEqual(state.status('home'), 'done')
        self.assertEqual(self.calls['next'], 1)
        self.assertNotIn('password', self.calls)

    def test_late_password_is_separate_from_initial_password_submission(self):
        self.late_password = True
        self.retain_center_panels = True
        self.run_flow()
        self.assertEqual(self.calls['password'], 1)
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'done')

    def test_same_named_initial_password_prompt_completes_before_next(self):
        self.initial_password_prompt = True
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['password'], 1)
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.runner().state.status('password'), 'done')
        self.assertIsNone(self.runner().state.optional_status('totp_reauth'))

    def test_initial_and_late_same_named_password_prompts_keep_separate_checkpoints(self):
        self.initial_password_prompt = True
        self.late_password = True
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['password'], 1)
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.runner().state.status('password'), 'done')
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'done')

    def test_uncertain_initial_same_named_continue_is_not_replayed(self):
        self.initial_password_prompt = True
        self.hold_initial_password = True
        with self.assertRaises(security.AuthenticationMethodReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        self.assertEqual(page.evaluate('window.initialPasswordPresses'), 1)
        self.assertEqual(self.runner().state.status('password'), 'attempting')
        self.assertIsNone(self.runner().state.status('next'))
        self.assertIsNone(self.runner().state.optional_status('totp_reauth'))
        self.restart()
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(page.evaluate('window.initialPasswordPresses'), 1)
        self.assertEqual(self.calls['password'], 1)
        self.assertNotIn('next', self.calls)

    def test_same_named_password_prompt_classifier_uses_next_context_and_checks_foreground_identity(self):
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('account');showInitialPassword()")
        self.assertEqual(flow.center_stage(page, CONFIG['full_name']), 'password')
        self.assertEqual(flow.center_stage(page, CONFIG['full_name'], after_next=True), 'reauth')
        page.locator('#initial-password').evaluate("e=>e.insertAdjacentHTML('afterbegin','<span>Other Surname • Facebook</span>')")
        with self.assertRaises(reg.RegistrationReviewRequired):
            flow.center_stage(page, CONFIG['full_name'])

    def test_resume_same_named_initial_password_from_account_attempt(self):
        self.initial_password_prompt = True
        self.fail_after = 'account'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        state = self.runner().state
        self.assertEqual(state.status('account'), 'attempting')
        self.assertIsNone(state.status('next'))
        self.restart()
        before = dict(self.calls)
        submitted = []
        original_password = security.confirm_two_factor_password
        def capture(*args, **kwargs):
            result = original_password(*args, **kwargs)
            submitted.append((page.evaluate('window.initialPasswordPresses'), page.evaluate('window.initialPasswordCorrect')))
            return result
        with patch.object(security, 'confirm_two_factor_password', side_effect=capture):
            self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        for step in ('submit', 'avatar', 'cover', 'entry', 'account'):
            self.assertEqual(self.calls[step], before[step])
        self.assertEqual(submitted, [(1, True)])
        self.assertEqual(self.calls['password'], 1)
        self.assertIsNone(self.runner().state.optional_status('totp_reauth'))

    def pause_at_late_password(self):
        self.late_password = True
        self.password_optional = True
        self.fail_after = 'next'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = next(p for p in self.context.pages if 'accountscenter.facebook.com' in p.url)
        self.assertEqual(flow.center_stage(page, 'Example Surname', after_next=True), 'reauth')
        self.assertEqual(self.runner().state.status('next'), 'attempting')
        self.restart()
        return page

    def test_resume_late_password_does_not_replay_next_or_remark(self):
        page = self.pause_at_late_password()
        presses = []
        original = flow.confirm_totp_reauth
        def capture(*args, **kwargs):
            original(*args, **kwargs)
            presses.append((page.evaluate('window.reauthPresses'), page.evaluate('window.reauthPasswordCorrect')))
        with patch.object(flow, 'confirm_totp_reauth', side_effect=capture):
            self.run_flow()
        self.assertEqual(presses, [(1, True)])
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.calls['remark'], 1)
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'done')

    def test_unconfirmed_late_continue_is_not_replayed_after_restart(self):
        self.hold_reauth = True
        page = self.pause_at_late_password()
        runner = self.runner()
        original_wait = runner._wait_stage
        runner._wait_stage = lambda p, choices, **kw: original_wait(p, choices, timeout_ms=250, **kw)
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', return_value=self.remark):
            with self.assertRaises(security.PasswordConfirmationReviewRequired):
                runner.run(self.context, login=lambda p: 'unused')
        self.assertEqual(page.evaluate('window.reauthPresses'), 1)
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'attempting')
        self.restart()
        with self.assertRaises(security.PasswordConfirmationReviewRequired):
            self.run_flow()
        self.assertEqual(page.evaluate('window.reauthPresses'), 1)
        self.assertEqual(self.calls['next'], 1)
        page.evaluate("document.querySelector('#reauth').remove();document.querySelector('#surface').removeAttribute('aria-hidden');render('success')")
        self.run_flow()
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'done')
        self.assertEqual(self.calls['next'], 1)

    def test_late_password_rejects_wrong_identity_or_unlinked_hidden_content(self):
        from account_creation.totp_reauth import confirm_totp_reauth
        page = self.pause_at_late_password()
        markup = page.content()
        changes = (
            "document.querySelector('#surface span').textContent='Other Surname • Facebook'",
            "document.querySelector('#surface span').style.display='none'",
            "document.querySelector('#surface span').setAttribute('aria-hidden','true')",
            "document.querySelector('#surface p').textContent='Unknown code instruction'",
            "document.querySelector('#otp').setAttribute('aria-busy','false')",
            "document.querySelector('#otp').setAttribute('aria-invalid','true')",
            "document.querySelector('#surface button').disabled=false",
            "document.querySelector('#surface').remove()",
            "document.querySelector('#surface').removeAttribute('aria-hidden')",
            "document.querySelector('#reauth p').textContent='Other instruction'",
            "document.querySelector('#reauth').insertAdjacentHTML('beforeend','<span>Other Surname • Facebook</span>')",
            "document.querySelector('#reauth').insertAdjacentHTML('beforeend','<form action=\"https://example.test/\"><input id=\"other-pw\" type=password></form>');document.querySelector('form').append(document.querySelector('#late-pw'))",
            "document.querySelector('#reauth').insertAdjacentHTML('afterend','<div role=dialog aria-modal=true>Other dialog</div>')",
        )
        for change in changes:
            with self.subTest(change=change):
                page.set_content(markup)
                page.evaluate(change)
                checkpoint = MagicMock()
                with self.assertRaises(security.PasswordConfirmationReviewRequired):
                    confirm_totp_reauth(page, 'Example Surname', 'fake-password', before_action=checkpoint, timeout_ms=200)
                checkpoint.assert_not_called()
                self.assertEqual(page.locator('#late-pw').input_value(), '')

    def pause_after_late_code_rejection(self):
        page = self.pause_at_late_password()
        page.evaluate(r'''() => {window.finishReauth=()=>{
          window.reauthPresses=(window.reauthPresses||0)+1;
          const old=document.querySelector('#otp').value;
          document.querySelector('#reauth').remove();
          document.querySelector('#surface').removeAttribute('aria-hidden');render('code');
          document.querySelector('#otp').value=old;
          document.querySelector('#otp').setAttribute('aria-invalid','true');
          document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            '<p id="rejection">This code isn\'t right. Please try again.</p>');
        }}''')
        with self.assertRaises(totp_code.TotpNextReviewRequired), patch.object(totp_code.time, 'time', return_value=60):
            self.runner().run(self.context, login=lambda p: 'unused')
        self.assertEqual(page.evaluate('window.reauthPresses'), 1)
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'attempting')
        self.assertEqual(self.runner().state.status('next'), 'attempting')
        self.restart()
        return page

    def test_rejected_code_after_password_allows_manual_fresh_code_without_repeating_password(self):
        page = self.pause_after_late_code_rejection()
        old = page.get_by_label('Enter code', exact=True).input_value()
        page.evaluate("() => {window.afterNext=()=>render('success')}")
        runner = self.runner()
        original = runner.op.click_totp_code_next
        submitted = []
        def next_code(p, *args, **kwargs):
            submitted.append(p.get_by_label('Enter code', exact=True).input_value())
            return original(p, *args, **kwargs)
        runner.op.click_totp_code_next = next_code
        with patch.object(flow, 'confirm_totp_reauth') as password, patch.object(totp_code.time, 'time', return_value=90):
            runner.run(self.context, login=lambda p: 'unused')
        password.assert_not_called()
        self.assertEqual(submitted, [totp_code._code_at(totp_code.TotpSetupKey(KEY), 90)])
        self.assertNotEqual(old, submitted[0])
        self.assertEqual(self.calls['next'], 2)
        self.assertEqual(self.calls['remark'], 1)
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(runner.state.optional_status('totp_reauth'), 'done')
        self.assertEqual(runner.state.status('home'), 'done')

    def test_unconfirmed_or_hidden_rejection_after_password_does_not_allow_next(self):
        page = self.pause_after_late_code_rejection()
        markup = page.content()
        changes = (
            "document.querySelector('#rejection').remove()",
            "document.querySelector('#rejection').setAttribute('aria-hidden','true')",
            "document.querySelector('#rejection').style.display='none'",
            "document.body.append(document.querySelector('#rejection'))",
            "document.querySelector('#otp').setAttribute('aria-invalid','false')",
            "document.querySelector('#otp').setAttribute('aria-busy','true')",
            "document.querySelector('#surface button').disabled=true",
            "document.querySelector('#surface span').textContent='Other Surname • Facebook'",
        )
        for change in changes:
            with self.subTest(change=change):
                page.set_content(markup)
                page.evaluate(change)
                with self.assertRaises((reg.RegistrationReviewRequired, security.PasswordConfirmationReviewRequired)):
                    self.run_flow()
                self.assertEqual(self.calls['next'], 1)
                self.assertEqual(self.runner().state.optional_status('totp_reauth'), 'attempting')

    def test_changed_key_after_password_rejection_does_not_allow_next(self):
        self.pause_after_late_code_rejection()
        self.remark = 'example@example.test|fake-password|' + base64.b32encode(b'other fictional key').decode().rstrip('=') + '|'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(self.calls['next'], 1)

    def test_late_password_checkpoint_failure_prevents_continue(self):
        from account_creation.totp_reauth import confirm_totp_reauth
        page = self.pause_at_late_password()
        with self.assertRaises(reg.RegistrationReviewRequired):
            confirm_totp_reauth(page, 'Example Surname', 'fake-password', timeout_ms=200,
                before_action=MagicMock(side_effect=reg.RegistrationReviewRequired('offline write failed')))
        self.assertIsNone(page.evaluate('window.reauthPresses'))
        self.assertFalse(getattr(page, '_yunyue_totp_reauth_submitted', False))

    def test_next_waits_for_transient_empty_modal_without_replaying(self):
        self.password_optional = True
        runner = self.runner()
        # Run normally, replacing Next handler with a delayed success before the click.
        original_fill = runner.op.fill_totp_setup_code
        def fill(page, *args, **kwargs):
            result = original_fill(page, *args, **kwargs)
            page.evaluate("() => {window.afterNext=()=>{document.querySelector('#surface').innerHTML='<div role=dialog aria-modal=true></div>';setTimeout(()=>render('success'),250)}}")
            return result
        runner.op.fill_totp_setup_code = fill
        self.fail_after = None
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=60):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(runner.state.status('home'), 'done')

    def test_next_waits_for_success_identity_before_done_and_home(self):
        self.password_optional = True
        self.retain_center_panels = True
        runner = self.runner()
        original_fill = runner.op.fill_totp_setup_code
        def fill(page, *args, **kwargs):
            result = original_fill(page, *args, **kwargs)
            page.evaluate("""() => {window.afterNext=()=>{
              render('success');const panel=document.querySelector('[data-stage=success]');
              const identity=panel.firstElementChild;identity.remove();
              panel.querySelector('h2').innerHTML='<span id="success-title">Two-factor authentication is on</span>';
              const modal=panel.closest('[role=dialog]');modal.removeAttribute('aria-label');
              modal.setAttribute('aria-labelledby','success-title');
              setTimeout(()=>panel.prepend(identity),500);
            }}""")
            return result
        runner.op.fill_totp_setup_code = fill
        events = []
        original_classifier = flow.center_stage
        def classify(*args, **kwargs):
            try:
                return original_classifier(*args, **kwargs)
            except flow.CenterContentPending as exc:
                if getattr(exc, 'diagnostic', None) and exc.diagnostic.reason == 'account_not_ready':
                    events.append('pending')
                raise
        original_done = runner.op.click_totp_setup_done
        def click_done(*args, **kwargs):
            self.assertIn('pending', events)
            result = original_done(*args, **kwargs)
            events.append('done')
            return result
        runner.op.click_totp_setup_done = click_done
        original_home = runner.op.return_to_facebook_home
        def home(page, **kwargs):
            self.assertEqual(events[-1], 'done')
            self.assertEqual(page.get_by_role('button', name='Done', exact=True).count(), 0)
            events.append('home')
            return original_home(page, **kwargs)
        runner.op.return_to_facebook_home = home
        with patch.object(flow, 'center_stage', side_effect=classify), patch.object(totp_code.time, 'time', return_value=60):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(events[-2:], ['done', 'home'])
        self.assertEqual(self.calls['next'], 1)
        self.assertEqual(self.calls['done'], 1)
        self.assertEqual(self.calls['remark'], 1)
        self.assertEqual(runner.state.status('home'), 'done')

    def pause_at_success_without_identity(self):
        self.retain_center_panels = True
        self.fail_after = 'next'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.restart()
        page = self.context.pages[0]
        page.evaluate("""() => {
          const panel=document.querySelector('[data-stage=success]');
          window.pendingIdentity=panel.firstElementChild;window.pendingIdentity.remove();
        }""")
        return page

    def test_resume_pending_next_waits_for_success_identity_without_replaying(self):
        page = self.pause_at_success_without_identity()
        runner = self.runner()
        before = dict(self.calls)
        original_wait = runner._wait_stage
        def wait(*args, **kwargs):
            page.evaluate("setTimeout(()=>document.querySelector('[data-stage=success]').prepend(window.pendingIdentity),250)")
            return original_wait(*args, **kwargs)
        runner._wait_stage = wait
        runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(len(self.context.pages), 1)
        self.assertEqual(self.calls['next'], before['next'])
        self.assertEqual(self.calls['remark'], before['remark'])
        self.assertEqual(self.calls['submit'], before['submit'])
        self.assertEqual(self.calls['done'], 1)
        self.assertEqual(runner.state.status('home'), 'done')

    def test_missing_success_identity_times_out_with_safe_diagnostic(self):
        from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic
        self.pause_at_success_without_identity()
        runner = self.runner()
        original_wait = runner._wait_stage
        runner._wait_stage = lambda p, choices, **kw: original_wait(p, choices, timeout_ms=250, **kw)
        with self.assertRaises(reg.RegistrationReviewRequired) as caught:
            runner.run(self.context, login=lambda p: 'logged_in')
        diagnostic = caught.exception.diagnostic
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('totp_stage', 'account_not_ready'))
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)), diagnostic)
        self.assertEqual(runner.state.status('next'), 'attempting')
        self.assertIsNone(runner.state.status('done'))
        self.assertEqual(self.calls['next'], 1)
        self.assertNotIn('done', self.calls)

    def test_success_duplicate_identity_waits_but_wrong_identity_stops(self):
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('success')")
        panel = page.locator('#surface [aria-hidden=false]')
        panel.evaluate('e=>e.prepend(e.firstElementChild.cloneNode(true))')
        with self.assertRaises(flow.CenterContentPending) as caught:
            flow.center_stage(page, CONFIG['full_name'], after_next=True)
        self.assertEqual(caught.exception.diagnostic.reason, 'account_not_ready')
        panel.evaluate("e=>e.firstElementChild.textContent='Other Surname • Facebook'")
        with self.assertRaises(reg.RegistrationReviewRequired) as caught:
            self.runner()._wait_stage(page, {'success'}, timeout_ms=250, wait_content=True)
        self.assertNotIsInstance(caught.exception, flow.CenterContentPending)
        self.assertEqual(caught.exception.diagnostic.reason, 'account_mismatch')
        self.assertNotIn('done', self.calls)

    def test_success_control_read_failure_is_diagnosed_without_raw_error(self):
        from account_creation.api_diagnostics import error_diagnostic
        page = self.pause_at_success_without_identity()
        runner = self.runner()
        with patch.object(flow, 'center_stage', side_effect=PlaywrightError('fictional sensitive details')):
            for read in (lambda: flow.recover_page(self.context, CONFIG['full_name'], pending_next=True),
                         lambda: runner._wait_stage(page, {'success'}, timeout_ms=250, wait_content=True)):
                with self.assertRaises(reg.RegistrationReviewRequired) as caught:
                    read()
                self.assertEqual(caught.exception.diagnostic.reason, 'page_changed')
                self.assertNotIn('sensitive details', str(caught.exception) + error_diagnostic(caught.exception))
        self.assertEqual(self.calls['next'], 1)
        self.assertNotIn('done', self.calls)

    def test_full_flow_then_repeat_skips_all_actions(self):
        result = self.run_flow()
        self.assertEqual(result.facebook_home_status, 'opened')
        before = dict(self.calls)
        self.restart()
        self.assertEqual(self.run_flow().status, 'resumed')
        self.assertEqual(self.calls, before)

    def test_full_flow_without_password_prompt_records_not_required(self):
        self.password_optional = True
        self.method_identity = False  # 用户实际方式页没有姓名行；依靠前序准确账号选择记录。
        self.account_transition_delay_ms = 90
        result = self.run_flow()
        self.assertEqual(result.facebook_home_status, 'opened')
        self.assertEqual(result.password_confirmation_status, 'not_required')
        self.assertEqual(self.runner().state.status('password'), 'skipped')
        self.assertNotIn('password', self.calls)
        for step in ('submit', 'avatar', 'cover', 'account', 'method', 'next', 'done'):
            self.assertEqual(self.calls[step], 1)
        before = dict(self.calls)
        self.restart()
        self.assertEqual(self.run_flow().password_confirmation_status, 'not_required')
        self.assertEqual(self.calls, before)

    def test_resume_method_page_after_account_click_skips_unrequested_password(self):
        self.password_optional = True
        self.method_identity = False
        self.fail_after = 'account'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(flow.center_stage(self.context.pages[0], CONFIG['full_name']), 'method')
        self.restart()
        self.assertEqual(self.run_flow().password_confirmation_status, 'not_required')
        self.assertNotIn('password', self.calls)
        self.assertEqual(self.calls['account'], 1)
        self.assertEqual(self.calls['submit'], 1)

    def test_resume_after_method_continue_preserves_password_skip_and_no_replay(self):
        self.password_optional = True
        self.retain_center_panels = True
        self.fail_after = 'method'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(self.runner().state.status('password'), 'skipped')
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['method'], 1)
        self.assertNotIn('password', self.calls)

    def test_method_page_cannot_skip_missing_account_selection_evidence(self):
        self.fail_after = 'entry'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        page.get_by_text('Choose an account to set up two-factor authentication.', exact=True).wait_for(state='visible')
        page.evaluate("render('method')")
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '页面超前'):
            self.run_flow()
        self.assertIsNone(self.runner().state.status('password'))
        self.assertNotIn('method', self.calls)

    def test_method_with_unlabelled_active_password_cannot_skip_confirmation(self):
        self.password_optional = True
        self.fail_after = 'account'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].locator('[role=dialog]').evaluate('e=>e.insertAdjacentHTML("beforeend","<input type=password>")')
        self.restart()
        with self.assertRaises(security.AuthenticationMethodReviewRequired):
            self.run_flow()
        self.assertIsNone(self.runner().state.status('password'))
        self.assertNotIn('method', self.calls)

    def test_method_page_with_wrong_account_cannot_skip_password(self):
        self.password_optional = True
        self.fail_after = 'account'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].locator('#surface span').evaluate("e=>e.textContent='Other Surname • Facebook'")
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '账号与配置不一致'):
            self.run_flow()
        self.assertIsNone(self.runner().state.status('password'))

    def test_required_password_is_still_confirmed_once(self):
        result = self.run_flow()
        self.assertEqual(result.password_confirmation_status, 'clicked')
        self.assertEqual(self.calls['password'], 1)
        self.assertEqual(self.runner().state.status('password'), 'done')

    def add_remember_card(self, page):
        page.evaluate('''html=>{
          window.actions={ok:0,outside:0,notNow:0,close:0,profile:0};
          document.querySelector('main').insertAdjacentHTML('beforeend',html);
        }''', CARD)

    def test_completed_workflow_can_accept_new_prompt_without_redoing_steps(self):
        self.run_flow()
        page = self.context.pages[0]
        self.add_remember_card(page)
        before = dict(self.calls)
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls, before)
        self.assertEqual(page.evaluate('actions.ok'), 1)
        self.assertEqual(self.runner().state.optional_status('remember_password'), 'done')

    def test_prompt_on_first_home_is_handled_before_profile_and_later_steps(self):
        runner = self.runner()
        original_submit, original_profile = runner.op.fill_and_submit_profile, runner.op.open_own_profile
        def submit(page, *args):
            value = original_submit(page, *args)
            page.set_content('''<main></main><button aria-label="Your profile" aria-expanded="false"
              onclick="const opened=this.getAttribute('aria-expanded')==='true';this.setAttribute('aria-expanded',String(!opened));
              document.querySelector('#identity').hidden=opened">Profile</button><a href="/me/" id="identity" hidden>Example Surname</a>''')
            self.add_remember_card(page)
            return value
        def profile(page, name):
            self.assertEqual(runner.state.optional_status('remember_password'), 'done')
            self.assertEqual(page.evaluate('actions.ok'), 1)
            return original_profile(page, name)
        runner.op.fill_and_submit_profile, runner.op.open_own_profile = submit, profile
        with patch.object(totp_code.time, 'time', return_value=60):
            self.assertEqual(runner.run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)

    def test_uncertain_remember_click_survives_restart_without_reclick(self):
        self.run_flow()
        page = self.context.pages[0]
        self.add_remember_card(page)
        page.locator('#accept').evaluate('e=>e.onclick=()=>actions.ok++')
        self.restart()
        original = flow.accept_remember_password
        def short(*args, **kwargs):
            return original(*args, **kwargs, timeout_ms=200)
        with patch.object(flow, 'accept_remember_password', side_effect=short), self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(self.runner().state.optional_status('remember_password'), 'attempting')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '未重复点击'):
            self.run_flow()
        self.assertEqual(page.evaluate('actions.ok'), 1)
        self.assertEqual(self.calls['submit'], 1)

    def test_done_return_home_also_accepts_prompt_before_workflow_completion(self):
        runner = self.runner()
        original = runner.op.return_to_facebook_home
        def return_home(*args, **kwargs):
            page = original(*args, **kwargs)
            self.add_remember_card(page)
            return page
        runner.op.return_to_facebook_home = return_home
        with patch.object(totp_code.time, 'time', return_value=60):
            self.assertEqual(runner.run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        self.assertEqual(self.context.pages[0].evaluate('actions.ok'), 1)
        self.assertEqual(runner.state.optional_status('remember_password'), 'done')
        self.assertEqual(runner.state.status('home'), 'done')

    def test_retained_aria_hidden_panels_classify_only_active_step(self):
        self.retain_center_panels = True
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/password_and_security/two_factor')
        for stage in ('account', 'password', 'method', 'setup', 'code', 'success'):
            with self.subTest(stage=stage):
                page.evaluate('render', stage)
                self.assertEqual(page.locator('[data-stage]').count(), 6)
                # CSS :visible includes offscreen retained pages; ARIA exclusion is necessary.
                self.assertTrue(page.locator('[aria-hidden=true] h2').first.is_visible())
                self.assertEqual(flow.center_stage(page, CONFIG['full_name']), stage)

    def test_full_flow_with_retained_panels_and_hidden_identities(self):
        self.retain_center_panels = True
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        for step in ('submit', 'entry', 'account', 'password', 'method', 'remark', 'next', 'done'):
            self.assertEqual(self.calls[step], 1)

    def test_resume_retained_success_only_clicks_done_without_rebinding(self):
        self.retain_center_panels = True
        self.fail_after = 'next'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        self.assertEqual(flow.center_stage(page, CONFIG['full_name']), 'success')
        page.locator('[data-stage=code] input').evaluate('e=>e.setAttribute("aria-invalid","true")')
        self.restart()
        before = dict(self.calls)
        with patch.object(home_nav, 'bounded_browser_call', side_effect=AssertionError('no window resize after Done')) as control:
            self.assertEqual(self.run_flow().facebook_home_status, 'opened')
            control.assert_not_called()
        for step in ('submit', 'entry', 'account', 'password', 'method', 'remark', 'next'):
            self.assertEqual(self.calls[step], before[step])
        self.assertEqual(self.calls['done'], 1)

    def test_return_failure_after_done_resumes_original_center_without_done_replay(self):
        runner = self.runner()
        runner.op.return_to_facebook_home = MagicMock(side_effect=home_nav.ReturnHomeReviewRequired('offline return failure'))
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises(home_nav.ReturnHomeReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        page = self.context.pages[0]
        self.assertEqual(flow.center_stage(page, CONFIG['full_name']), 'center')
        self.assertEqual(self.runner().state.status('done'), 'done')
        self.restart()
        before = dict(self.calls)
        with patch.object(home_nav, 'bounded_browser_call', side_effect=AssertionError('no window resize after Done')) as control:
            self.assertEqual(self.run_flow().facebook_home_status, 'opened')
            control.assert_not_called()
        self.assertEqual(self.calls['done'], 1)
        for step in ('submit', 'entry', 'account', 'password', 'method', 'remark', 'next'):
            self.assertEqual(self.calls[step], before[step])
        self.assertEqual(len(self.context.pages), 1)

    def test_hidden_matching_account_cannot_replace_active_wrong_account(self):
        self.retain_center_panels = True
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('success')")
        page.locator('[data-stage=success] span').evaluate("e=>e.textContent='Other Surname • Facebook'")
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '账号与配置不一致'):
            flow.center_stage(page, CONFIG['full_name'])

    def test_two_active_stages_still_stop_instead_of_selecting_latest(self):
        self.retain_center_panels = True
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('success');const p=document.querySelector('[data-stage=setup]');p.setAttribute('aria-hidden','false');p.removeAttribute('style')")
        with self.assertRaises(flow.CenterContentPending):
            flow.center_stage(page, CONFIG['full_name'])

    def test_aria_hidden_error_does_not_allow_uncertain_next_retry(self):
        self.fail_after = 'next'
        runner = self.runner()
        original = runner.op.click_totp_code_next
        def no_response(page, *args, **kwargs):
            page.get_by_role('button', name='Next', exact=True).evaluate('''e=>e.onclick=()=>{
              document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
                "<p aria-hidden='true'>This code isn't right. Please try again.</p>");}''')
            return original(page, *args, **kwargs)
        runner.op.click_totp_code_next = no_response
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises(reg.RegistrationReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '未重发 Next'):
            self.run_flow()
        self.assertEqual(self.calls['next'], 1)

    def test_restart_after_submit_never_submits_again(self):
        self.fail_after = 'submit'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['invite'], 1)

    def test_resumed_settings_waits_for_delayed_entry_instead_of_clicking_again(self):
        self.entry_delay_ms = 220
        self.fail_after = 'settings'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        for step in ('entry', 'account', 'submit', 'profile', 'avatar', 'cover'):
            self.assertEqual(self.calls[step], 1)

    def test_entry_modal_skeleton_is_awaited_without_reclick(self):
        self.entry_delay_ms = 180
        self.entry_skeleton = True
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['entry'], 1)
        self.assertEqual(self.calls['account'], 1)

    def test_restart_with_pending_bare_center_waits_in_original_page(self):
        self.entry_delay_ms = 700
        self.fail_after = 'entry'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        self.assertEqual(flow.center_stage(page, CONFIG['full_name']), 'center')
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['entry'], 1)
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(len(self.context.pages), 1)

    def test_pending_entry_timeout_keeps_attempt_record_and_does_not_reclick(self):
        self.entry_never = True
        runner = self.runner()
        original = runner._wait_stage
        runner._wait_stage = lambda page, choices, timeout_ms=30000, **kw: original(page, choices, timeout_ms=200, **kw)
        with self.assertRaises(reg.RegistrationReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(runner.state.status('entry'), 'attempting')
        self.restart()
        second = self.runner()
        original_second = second._wait_stage
        second._wait_stage = lambda page, choices, timeout_ms=30000, **kw: original_second(page, choices, timeout_ms=200, **kw)
        with self.assertRaises(reg.RegistrationReviewRequired):
            second.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(self.calls['entry'], 1)
        self.assertNotIn('account', self.calls)
        self.assertEqual(len(self.context.pages), 1)

    def test_pending_entry_missing_center_cannot_be_sent_again_from_settings(self):
        self.fail_after = 'entry'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].goto('https://www.facebook.com/settings')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '原账号中心页面已丢失'):
            self.run_flow()
        self.assertEqual(self.calls['entry'], 1)
        self.assertNotIn('account', self.calls)

    def test_pending_entry_wrong_account_is_not_confirmed_or_selected(self):
        self.fail_after = 'entry'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        page.wait_for_timeout(20)
        page.locator('[role=dialog] button span').first.evaluate("e=>e.textContent='Other Surname'")
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '姓名或Facebook平台'):
            self.run_flow()
        self.assertEqual(self.calls['entry'], 1)
        self.assertNotIn('account', self.calls)
        self.assertEqual(self.runner().state.status('entry'), 'attempting')

    def test_multiple_pending_bare_centers_are_not_chosen_arbitrarily(self):
        self.entry_never = True
        self.fail_after = 'entry'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.new_page().goto('https://accountscenter.facebook.com/password_and_security/two_factor')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '多个待恢复2FA窗口'):
            self.run_flow()
        self.assertEqual(self.calls['entry'], 1)

    def test_restart_after_each_center_action_reconciles_next_page_without_replay(self):
        for failure in ('entry', 'account', 'password', 'method', 'remark', 'next', 'done'):
            with self.subTest(failure=failure):
                # 每种故障独立的浏览器上下文和临时文件。
                self.setUp()
                self.fail_after = failure
                with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
                    self.run_flow()
                self.restart()
                result = self.run_flow()
                self.assertEqual(result.facebook_home_status, 'opened')
                self.assertEqual(self.calls['submit'], 1)
                self.assertEqual(self.calls['avatar'], 1)
                self.assertEqual(self.calls['cover'], 1)
                self.assertEqual(self.calls[failure], 1)

    def test_unchanged_code_page_after_next_attempt_does_not_resend(self):
        self.fail_after = 'next'
        op = self.op()
        original = op.click_totp_code_next
        def no_response(page, *args, **kwargs):
            page.get_by_role('button', name='Next', exact=True).evaluate('e=>e.onclick=()=>{}')
            return original(page, *args, **kwargs)
        op.click_totp_code_next = no_response
        runner = self.runner()
        runner.op = op
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '未重发 Next'):
            self.run_flow()
        self.assertEqual(self.calls['next'], 1)

    def test_explicitly_rejected_code_allows_new_code_and_one_retry(self):
        self.fail_after = 'next'
        runner = self.runner()
        original = runner.op.click_totp_code_next
        def rejected(page, *args, **kwargs):
            page.get_by_role('button', name='Next', exact=True).evaluate('''e=>e.onclick=()=>{
              const p=document.createElement('p');p.textContent="This code isn't right. Please try again.";
              document.querySelector('[role=dialog]').append(p);document.querySelector('#otp').setAttribute('aria-invalid','true');}''')
            return original(page, *args, **kwargs)
        runner.op.click_totp_code_next = rejected
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        page = self.context.pages[0]
        page.get_by_role('button', name='Next', exact=True).evaluate("e=>e.onclick=()=>render('success')")
        self.restart()
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=90):
            self.assertEqual(self.runner().run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        self.assertEqual(self.calls['next'], 2)
        self.assertEqual(self.calls['submit'], 1)

    def test_restart_on_code_page_refills_instead_of_reusing_old_period(self):
        runner = self.runner()
        original = runner.op.fill_totp_setup_code
        def filled(*args):
            original(*args)
            raise PlaywrightError('crash after input')
        runner.op.fill_totp_setup_code = filled
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        page = self.context.pages[0]
        self.assertEqual(page.get_by_label('Enter code').input_value(), totp_code._code_at(totp_code.TotpSetupKey(KEY), 60))
        self.restart()
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=90):
            self.assertEqual(self.runner().run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)

    def test_password_ambiguous_same_form_does_not_resubmit(self):
        self.fail_after = 'password'
        runner = self.runner()
        original = runner.op.confirm_two_factor_password
        def no_response(page, *args, **kwargs):
            page.get_by_role('button', name='Continue', exact=True).evaluate('e=>e.onclick=()=>{}')
            return original(page, *args, **kwargs)
        runner.op.confirm_two_factor_password = no_response
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '结果仍不明确'):
            self.run_flow()
        self.assertEqual(self.calls['password'], 1)

    def test_missing_center_window_after_next_is_not_reinitialized(self):
        self.fail_after = 'next'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.context.pages[0].goto('https://www.facebook.com/')
        self.restart()
        # 在未能重新核对本人主页/绑定结果前停止，不再打开绑定入口。
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertEqual(self.calls['entry'], 1)
        self.assertEqual(self.calls['next'], 1)

    def test_background_failure_skips_completed_avatar(self):
        self.fail_after = 'cover'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['avatar'], 1)
        self.assertEqual(self.calls['cover'], 2)  # 原图及saving保护由图片存储测试覆盖。

    def test_completed_avatar_resume_does_not_force_scroll_before_cover_or_reupload(self):
        self.fail_after = 'cover'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        page = self.context.pages[0]
        page.evaluate('''() => {document.body.style.minHeight='3000px';window.scrollTo(0,800);}''')
        self.assertGreater(page.evaluate('window.scrollY'), 0)
        self.restart()
        runner = self.runner()
        cover = runner.op.upload_and_save_cover
        seen = []
        def verify_position(*args):
            seen.append(args[0].evaluate('window.scrollY'))
            return cover(*args)
        runner.op.upload_and_save_cover = verify_position
        with patch.object(totp_code.time, 'time', return_value=60):
            self.assertEqual(runner.run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        self.assertEqual(seen, [800])
        self.assertEqual(self.calls['avatar'], 1)
        self.assertEqual(self.calls['submit'], 1)

    def test_settings_failure_resumes_on_new_layout_without_profile_or_image_replay(self):
        self._assert_settings_failure_resumes_without_replay()

    def test_settings_failure_resumes_through_see_more_card_and_finishes_without_replay(self):
        self.new_center_card = True
        self._assert_settings_failure_resumes_without_replay()

    def _assert_settings_failure_resumes_without_replay(self):
        self.sidebar_settings = True
        self.fail_after = 'settings'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.restart()
        runner = self.runner()
        runner.op.open_settings_page = lambda page: settings.open_settings_page(page, timeout_ms=350)
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=60):
            result = runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(result.facebook_home_status, 'opened')
        for step in ('submit', 'invite', 'profile', 'avatar', 'cover'):
            self.assertEqual(self.calls[step], 1)
        self.assertEqual(runner.state.status('settings'), 'done')

    def test_settings_resume_with_wrong_account_stops_before_security_entry(self):
        self.sidebar_settings = True
        self.fail_after = 'settings'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].locator('#identity').evaluate("e=>e.textContent='Other Surname'")
        self.restart()
        with self.assertRaises(settings.SettingsNavigationReviewRequired):
            self.run_flow()
        self.assertNotIn('entry', self.calls)
        for step in ('submit', 'profile', 'avatar', 'cover'):
            self.assertEqual(self.calls[step], 1)

    def test_settings_page_cannot_skip_missing_registration_or_image_proofs(self):
        self.fail_after = 'submit'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].goto('https://www.facebook.com/settings')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '核查记录不足'):
            self.run_flow()
        self.assertEqual(self.calls['submit'], 1)
        self.assertNotIn('avatar', self.calls)
        self.assertNotIn('entry', self.calls)

    def test_resume_after_span_profile_confirmation_failure_never_resubmits_registration(self):
        runner = self.runner()
        original = runner.op.open_own_profile
        def unrecognized_header(page, name):
            original(page, name)
            page.set_content('''<main><div><div><button aria-label="Profile picture actions">Photo</button></div>
              <div role="button"><span>Example Surname</span></div><a href="#edit">Edit profile</a>
              </div></main>''')
            raise reg.RegistrationReviewRequired('old heading-only confirmation failed')
        runner.op.open_own_profile = unrecognized_header
        with self.assertRaises(reg.RegistrationReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertNotIn('avatar', self.calls)
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['invite'], 1)
        self.assertEqual(self.calls['profile'], 1)
        self.assertEqual(self.calls['avatar'], 1)

    def test_resume_paused_avatar_checks_background_identity_without_menu_click(self):
        self.fail_after = 'avatar'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        page.set_content('''<main aria-hidden="true"><div>
          <button aria-label="Profile picture actions">Photo</button>
          <div role="button"><span>Example Surname</span></div><a href="#edit">Edit profile</a>
          </div></main><div role="dialog" aria-modal="true" aria-label="Choose profile picture">Preview</div>''')
        self.restart()
        runner = self.runner()
        runner.avatar_store.state.return_value = {'status': 'preview_ready'}
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=60):
            result = runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(result.facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['profile'], 1)
        self.assertEqual(self.calls['avatar'], 2)

    def test_paused_avatar_with_wrong_background_account_cannot_resume(self):
        self.fail_after = 'avatar'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        page = self.context.pages[0]
        page.set_content('''<main aria-hidden="true"><div>
          <button aria-label="Profile picture actions">Photo</button>
          <div role="button">Other Surname</div><a href="#edit">Edit profile</a>
          </div></main><div role="dialog" aria-modal="true" aria-label="Choose profile picture">Preview</div>''')
        self.restart()
        runner = self.runner()
        runner.avatar_store.state.return_value = {'status': 'preview_ready'}
        with self.assertRaises(reg.RegistrationReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['avatar'], 1)

    def test_resume_inflight_avatar_preserves_original_upload_without_profile_menu_click(self):
        self.fail_after = 'avatar'
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.context.pages[0].set_content('''<main aria-hidden="true"><div>
          <button aria-label="Profile picture actions">Photo</button>
          <div role="button"><span>Example Surname</span></div><a href="#edit">Edit profile</a>
          </div></main><div role="dialog" aria-modal="true" aria-label="Choose profile picture">Uploading</div>''')
        self.restart()
        runner = self.runner()
        runner.avatar_store.state.return_value = {'status': 'uploading'}
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), \
                patch.object(totp_code.time, 'time', return_value=60):
            result = runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(result.facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)
        self.assertEqual(self.calls['profile'], 1)
        self.assertEqual(self.calls['avatar'], 2)

    def test_replaced_key_in_remark_never_generates_code(self):
        self.fail_after = 'remark'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.remark = 'prefix|' + base64.b32encode(b'another public fake key').decode().rstrip('=') + '|'
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '设置密钥与本任务不一致'):
            self.run_flow()
        self.assertNotIn('next', self.calls)

    def test_missing_registration_with_existing_workflow_cannot_submit_again(self):
        self.fail_after = 'account'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        # 仅删除临时测试文件，模拟注册记录丢失；后续进度必须阻止重注册。
        self.runner().registration.path.unlink()
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '检查点与后续进度冲突'):
            self.run_flow()
        self.assertEqual(self.calls['submit'], 1)

    def test_completed_images_need_no_file_access_or_new_reservations(self):
        self.fail_after = 'password'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.restart()
        runner = self.runner()
        runner.avatar_store.reserve.side_effect = AssertionError('must not allocate again')
        runner.cover_store.reserve.side_effect = AssertionError('must not allocate again')
        with patch.object(flow.AdsPowerRemarkClient, 'get_remark', side_effect=lambda env: self.remark), patch.object(totp_code.time, 'time', return_value=60):
            self.assertEqual(runner.run(self.context, login=lambda p: 'logged_in').facebook_home_status, 'opened')
        runner.avatar_store.reserve.assert_not_called()
        runner.cover_store.reserve.assert_not_called()

    def test_click_checkpoint_write_failure_prevents_continue(self):
        runner = self.runner()
        save = runner.state.mark
        def fail(step, status='done'):
            if step == 'password' and status == 'attempting':
                raise reg.RegistrationReviewRequired('offline fsync failure')
            save(step, status)
        with patch.object(runner.state, 'mark', side_effect=fail), self.assertRaises(reg.RegistrationReviewRequired):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.assertEqual(flow.center_stage(self.context.pages[0], CONFIG['full_name']), 'password')
        self.assertIsNone(self.runner().state.status('password'))
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['submit'], 1)

    def test_outside_code_error_does_not_allow_an_uncertain_next_retry(self):
        self.fail_after = 'next'
        runner = self.runner()
        original = runner.op.click_totp_code_next
        def no_response(page, *args, **kwargs):
            page.get_by_role('button', name='Next', exact=True).evaluate('''e=>e.onclick=()=>{
              document.body.insertAdjacentHTML('beforeend', "<p>This code isn't right. Please try again.</p>");}''')
            return original(page, *args, **kwargs)
        runner.op.click_totp_code_next = no_response
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '未重发 Next'):
            self.run_flow()
        self.assertEqual(self.calls['next'], 1)

    def test_password_page_with_another_account_identifier_stops(self):
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('password')")
        page.locator('#surface span').evaluate("e=>e.textContent='Other Surname • Facebook'")
        with self.assertRaises(reg.RegistrationReviewRequired):
            flow.center_stage(page, CONFIG['full_name'])

    def test_done_then_back_delivered_can_resume_home_only(self):
        runner = self.runner()
        def back_only(page, **kwargs):
            page.goto('https://www.facebook.com/settings')
            raise PlaywrightError('crash after Back')
        runner.op.return_to_facebook_home = back_only
        with patch.object(totp_code.time, 'time', return_value=60), self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            runner.run(self.context, login=lambda p: 'logged_in')
        self.restart()
        self.assertEqual(self.run_flow().facebook_home_status, 'opened')
        self.assertEqual(self.calls['done'], 1)
        self.assertEqual(self.calls['submit'], 1)

    def test_registration_unknown_result_with_creation_form_stops(self):
        runner = self.runner()
        runner.registration.checkpoint('submitting')
        page = self.context.new_page()
        page.goto('https://www.facebook.com/chinabusinesses/userprofile/?token=fake&id=1')
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow()
        self.assertNotIn('submit', self.calls)

    def test_wrong_or_duplicate_center_accounts_stop(self):
        page = self.context.new_page()
        page.goto('https://accountscenter.facebook.com/')
        page.evaluate("render('success')")
        page.locator('span').first.evaluate("e=>e.textContent='Other Surname • Facebook'")
        with self.assertRaises(reg.RegistrationReviewRequired):
            flow.center_stage(page, CONFIG['full_name'])
        page.evaluate("render('success');document.querySelector('#surface').append(document.querySelector('[role=dialog]').cloneNode(true))")
        with self.assertRaises(reg.RegistrationReviewRequired):
            flow.center_stage(page, CONFIG['full_name'])

    def test_ambiguous_tabs_stop_instead_of_picking_first(self):
        for _ in range(2):
            page = self.context.new_page()
            page.goto('https://www.facebook.com/')
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '多个Facebook'):
            flow.recover_page(self.context, CONFIG['full_name'])

    def test_changed_remark_is_not_overwritten_after_uncertain_write(self):
        self.fail_after = 'remark'
        with self.assertRaises((PlaywrightError, reg.RegistrationReviewRequired)):
            self.run_flow()
        self.remark = 'manually-changed|' + KEY + '|'
        self.restart()
        with self.assertRaisesRegex(reg.RegistrationReviewRequired, '备注写入结果'):
            self.run_flow()
        self.assertEqual(self.calls['remark'], 1)


if __name__ == '__main__':
    unittest.main()
