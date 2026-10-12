import base64
import asyncio
import html
import json
import sys
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from browser_control import bounded_browser_call
from approval_queue import ReviewRequired
from facebook_approval import TwoFactorHandler, run_approval, scan_requests, verify_approval_result, _redact
from totp_support import TotpCandidate, generate_totp

CONFIRM = '[role="button"][data-surface$="approve-request-modal-confirm-button"]'
FIXED_TIME = 1234567890
KEYS = [base64.b32encode(value).decode().rstrip("=") for value in
        [b"12345678901234567890", b"abcdefghijklmnopqrst", b"ABCDEFGHIJKLMNOPQRST"]]


class BrowserApprovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.page = self.browser.new_page()
        self.page.set_default_timeout(2000)
        self.responded, self.confirmed, self.submitted = [], 0, []
        self.target_active = True
        self.otp_mode = "none"
        self.expected_code = generate_totp(TotpCandidate(KEYS[1]), FIXED_TIME)
        self.rows = [("other@example.test", "Removed user"), ("target@example.test", "Removed user")]
        self.provider = MagicMock(return_value=KEYS[0] + "|" + KEYS[1])
        self.remove_on_success = True
        self.verify_behavior = "normal"
        self.initial_challenge = False
        self.verifying_full_page = False
        self.page.route("**/*", self.route)

    def tearDown(self):
        self.page.close()
        self.temporary.cleanup()

    def route(self, route):
        path = route.request.url.split("fixture.invalid", 1)[-1].split('?',1)[0]
        if path == "/requests":
            route.fulfill(content_type="text/html", body=self.fixture())
        elif path == "/respond":
            self.responded.append(json.loads(route.request.post_data)["index"])
            route.fulfill(content_type="application/json", body="{}")
        elif path == "/complete":
            self.confirmed += 1
            self.target_active = not self.remove_on_success
            route.fulfill(content_type="application/json", body="{}")
        elif path == "/verify":
            body = json.loads(route.request.post_data)
            self.submitted.append(body["code"])
            ok = body["code"] == self.expected_code
            if ok:
                if self.initial_challenge:
                    self.initial_challenge, self.otp_mode = False, "none"
                else:
                    self.target_active = not self.remove_on_success
            route.fulfill(content_type="application/json", body=json.dumps({"ok": ok, "behavior": self.verify_behavior}))
        else:
            route.fulfill(status=404, body="not found")

    def fixture(self):
        rows = ""
        for index, (email, kind) in enumerate(self.rows):
            if email == "target@example.test" and not self.target_active:
                continue
            rows += f'''<div class="row"><p><strong>{html.escape(kind)}</strong> requested to add <b>{html.escape(email)}</b> to this business. Please review this request and approve it only if it's legitimate.</p><button onclick="respond({index})">Respond</button></div>'''
        if not rows:
            rows = "<p>No pending requests</p>"
        auth = self.auth_markup()
        if self.otp_mode == "iframe":
            auth = '<iframe id="auth-frame" style="display:none;width:500px;height:250px" srcdoc="' + html.escape(auth, quote=True) + '"></iframe>'
        return '''<!doctype html><style>.row{display:flex;align-items:center;min-height:80px} .row p{width:650px;margin:10px} [role=dialog]{background:white;padding:20px;border:1px solid black;position:fixed;top:150px;left:100px} </style>
<div role="tab" aria-label="Needs review" aria-selected="true" ''' + ('style="display:none"' if self.initial_challenge else '') + '''>Needs review</div>''' + rows + '''
<div id="detail" role="dialog" style="display:none"><p>Request details</p><button onclick="document.getElementById('detail').style.display='none';document.getElementById('confirm').style.display='block'">Approve</button></div>
<div id="confirm" role="dialog" style="display:none"><button role="button" data-surface="/test/approve-request-modal-confirm-button" onclick="confirmRequest()">Approve</button></div>''' + auth + '''
<script>
async function respond(index){await fetch('/respond',{method:'POST',body:JSON.stringify({index})});document.getElementById('detail').style.display='block'}
async function confirmRequest(){document.getElementById('confirm').style.display='none';
''' + ("await fetch('/complete',{method:'POST'});" if self.otp_mode == "none" else
       "document.getElementById('auth-frame').style.display='block';" if self.otp_mode == "iframe" else
       "document.getElementById('auth').style.display='block';") + '''}
</script>'''

    def auth_markup(self):
        if self.otp_mode == "none":
            return ""
        instruction = "Enter the code from your authenticator app"
        if self.otp_mode == "sms":
            instruction = "Two-factor authentication: We sent a code to your phone"
        if self.otp_mode == "unknown":
            inputs = '<input type="text"><input type="text">'
        elif self.otp_mode == "split":
            inputs = ''.join('<input type="text" autocomplete="one-time-code" maxlength="1">' for _ in range(6))
        else:
            inputs = '<input type="text" name="approvals_code" autocomplete="one-time-code" maxlength="6">'
        button='<button id="verify" onclick="verifyCode()">Continue</button>'
        if self.otp_mode in ('disabled_continue','aria_disabled_continue'):
            inputs='<label for="code-field">Code</label><input id="code-field" type="text" autocomplete="off" maxlength="6">'
            button=('<button id="verify" disabled onclick="verifyCode()">Continue</button>' if self.otp_mode=='disabled_continue' else
                    '<div role="button" id="verify" aria-disabled="true" tabindex="0" onclick="verifyCode()">Continue</div>')
        if self.otp_mode in ('real_modal','ambiguous_labels','stuck_continue'):
            instruction="Confirm it’s you with your authentication app. Enter the 6-digit code for this account from the two-factor authentication app that you set up."
            inputs='<input type="text" aria-label="Search" value="unrelated"><input id="_dynamic_code_42" type="text" autocomplete="off" aria-invalid="false"><label for="_dynamic_code_42">Code</label>'
            if self.otp_mode=='ambiguous_labels':
                inputs+='<input id="_dynamic_code_43" type="text"><label for="_dynamic_code_43">Code</label>'
            button='<div aria-hidden="true"><div role="button" onclick="throw new Error(\'hidden button clicked\')">Continue</div></div><div role="button" id="verify" aria-disabled="true" tabindex="-1" onclick="verifyCode()"><span>Continue</span></div><div role="button">Try another way</div>'
        display = "block" if self.otp_mode == "iframe" or self.initial_challenge else "none"
        return f'''<div id="auth" role="dialog" style="display:{display}"><p>{instruction}</p>{inputs}<div role="alert" id="error"></div>{button}</div>
<script>
document.querySelectorAll('#auth input').forEach(e=>e.addEventListener('input',()=>document.getElementById('error').innerText=''));
if(['disabled_continue','aria_disabled_continue'].includes('{self.otp_mode}')){{
document.getElementById('code-field').addEventListener('input',e=>{{
const enabled=e.target.value.length===6,button=document.getElementById('verify');
button.disabled=!enabled;button.setAttribute('aria-disabled',String(!enabled));
}});
}}
if('{self.otp_mode}'==='real_modal'){{
document.getElementById('_dynamic_code_42').addEventListener('input',e=>{{
setTimeout(()=>{{document.getElementById('verify').setAttribute('aria-disabled',String(e.target.value.length!==6));}},100);
}});
}}
async function verifyCode(){{
const button=document.getElementById('verify');button.disabled=true;
const codeField=document.getElementById('_dynamic_code_42');
const code=codeField ? codeField.value : Array.from(document.querySelectorAll('#auth input')).map(e=>e.value).join('');
const result=await (await fetch('https://fixture.invalid/verify',{{method:'POST',body:JSON.stringify({{code}})}})).json();
if(result.behavior.startsWith('verifying_')){{
const auth=document.getElementById('auth');
const savedInputs=Array.from(auth.querySelectorAll('input'));
for(const input of savedInputs)input.style.display='none';
button.setAttribute('aria-busy','true');button.innerText='';
document.getElementById('error').innerText='Verifying your code';
if({str(self.verifying_full_page).lower()})auth.removeAttribute('role');
if(result.behavior==='verifying_timeout')return;
await new Promise(resolve=>setTimeout(resolve,2600));
if(result.behavior==='verifying_blocked'){{
document.getElementById('error').innerText='Too many attempts. Try again later.';return;
}}
for(const input of savedInputs)input.style.display='';
button.removeAttribute('aria-busy');button.innerText='Continue';
}}
button.disabled=false;
if(result.ok){{document.getElementById('auth').style.display='none';
if(window.parent!==window)window.parent.document.getElementById('auth-frame').style.display='none';}}
else if(result.behavior==='blocked') document.getElementById('error').innerText='Too many attempts. Try again later.';
else if(result.behavior!=='silent') document.getElementById('error').innerText='The code is incorrect.';
}}
</script>'''

    def run_flow(self, timeout=3, attempt_budget=None):
        self.page.goto("https://fixture.invalid/requests")
        handler = TwoFactorHandler(self.page, self.provider, 1, self.directory, timeout,
                                   clock=lambda: FIXED_TIME, attempt_budget=attempt_budget,
                                   environment_id='test-env', screenshot_dir=self.directory / 'screenshots')
        checkpoint = MagicMock()
        with patch("facebook_approval.TwoFactorHandler", return_value=handler):
            result = run_approval(self.page, {"id": 1, "temp_email": "target@example.test"}, checkpoint,
                                  self.provider, CONFIRM, "https://fixture.invalid/requests", timeout, self.directory)
        return result, checkpoint, handler

    def test_only_target_type_and_exact_email_row_is_clicked(self):
        self.rows = [("target@example.test", "Active user"), ("target@example.test", "Removed user"),
                     ("other@example.test", "Removed user")]
        result, checkpoint, _ = self.run_flow()
        self.assertEqual(result, "completed")
        self.assertEqual(self.responded, [1])
        self.assertEqual(self.confirmed, 1)
        checkpoint.assert_called_once()
        self.provider.assert_not_called()

    def test_wrong_type_or_email_is_not_approved(self):
        self.rows = [("target@example.test", "Other request: Removed user"), ("other@example.test", "Removed user")]
        result, checkpoint, _ = self.run_flow()
        self.assertEqual(result, "no_match")
        self.assertEqual(self.responded, [])
        checkpoint.assert_not_called()

    def test_duplicate_target_rows_require_review(self):
        self.rows = [("target@example.test", "Removed user")] * 2
        with self.assertRaises(ReviewRequired):
            self.run_flow()
        self.assertEqual(self.responded, [])

    def test_removed_description_does_not_match_next_rows_button(self):
        self.page.set_content('''<div role="tab" aria-label="Needs review" aria-selected="true">Needs review</div>
<div><p style="height:80px">Removed user requested to add target@example.test to this business.</p>
<div style="margin-top:150px">Different request<button>Respond</button></div></div>''')
        scan = scan_requests(self.page, "target@example.test", "marker")
        self.assertEqual(scan["descriptions"], 1)
        self.assertEqual(scan["targets"], 0)

    def test_second_candidate_after_explicit_wrong_code_and_refresh_verification(self):
        self.otp_mode = "totp"
        result, checkpoint, handler = self.run_flow()
        self.assertEqual(result, "completed")
        self.assertEqual(self.submitted, [generate_totp(TotpCandidate(KEYS[0]), FIXED_TIME), self.expected_code])
        self.assertEqual(handler.attempts, 2)
        checkpoint.assert_called_once()
        self.provider.assert_called_once()

    def test_login_challenge_then_returns_to_requests(self):
        self.otp_mode, self.initial_challenge = "totp", True
        self.provider.return_value = KEYS[1]
        result, checkpoint, handler = self.run_flow()
        self.assertEqual(result, "completed")
        self.assertEqual(handler.attempts, 1)
        self.assertEqual(self.responded, [1])
        checkpoint.assert_called_once()

    def test_iframe_totp_and_six_digit_boxes(self):
        for mode in ["iframe", "split"]:
            with self.subTest(mode=mode):
                self.otp_mode, self.target_active = mode, True
                self.provider.return_value = KEYS[1]
                result, _, _ = self.run_flow()
                self.assertEqual(result, "completed")

    def test_unknown_challenge_does_not_fill_anything_and_saves_diagnostics(self):
        self.otp_mode = "unknown"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.3)
        self.assertEqual(self.submitted, [])
        self.provider.assert_not_called()
        self.assertTrue(list(self.directory.glob("*/page-structure.json")))

    def test_sms_challenge_does_not_use_totp(self):
        self.otp_mode = "sms"
        with self.assertRaises(ReviewRequired):
            self.run_flow()
        self.assertEqual(self.submitted, [])
        self.provider.assert_not_called()

    def test_no_explicit_error_does_not_try_another_candidate(self):
        self.otp_mode, self.verify_behavior, self.expected_code = "totp", "silent", "impossible"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4)
        self.assertEqual(len(self.submitted), 1)

    def test_attempt_limit_page_does_not_try_another_candidate(self):
        self.otp_mode, self.verify_behavior, self.expected_code = "totp", "blocked", "impossible"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4)
        self.assertEqual(len(self.submitted), 1)

    def test_missing_secret_does_not_submit(self):
        self.otp_mode, self.provider.return_value = "totp", "email@example.test|ordinaryPassword"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4)
        self.assertEqual(self.submitted, [])

    def test_initially_disabled_continue_allows_code_fill_before_click(self):
        for mode in ('disabled_continue','aria_disabled_continue'):
            with self.subTest(mode=mode):
                self.otp_mode,self.target_active=mode,True
                self.provider.return_value=KEYS[1]
                before=len(self.submitted)
                result,_,handler=self.run_flow()
                self.assertEqual(result,'completed')
                self.assertEqual(self.submitted[before:],[self.expected_code])
                self.assertEqual(handler.attempts,1)

    def test_real_modal_uses_linked_code_label_and_visible_continue(self):
        self.otp_mode,self.initial_challenge='real_modal',True
        self.provider.return_value=KEYS[1]
        result,_,handler=self.run_flow()
        self.assertEqual(result,'completed')
        self.assertEqual(self.submitted,[self.expected_code])
        self.assertEqual(handler.attempts,1)

    def test_initial_2fa_verifying_without_input_continues_to_exact_target(self):
        for full_page in (False, True):
            with self.subTest(full_page=full_page):
                self.otp_mode, self.initial_challenge = 'totp', True
                self.verify_behavior = 'verifying_success'
                self.verifying_full_page = full_page
                self.provider.return_value = KEYS[1]
                self.target_active = True
                self.responded, self.confirmed, self.submitted = [], 0, []
                result, checkpoint, handler = self.run_flow(timeout=4)
                self.assertEqual(result, 'completed')
                self.assertEqual(self.responded, [1])
                self.assertEqual(self.confirmed, 1)
                checkpoint.assert_called_once()
                self.assertEqual(self.submitted, [self.expected_code])
                self.assertEqual(handler.attempts, 1)
                self.assertTrue(any('正在验证-等待结果' in f.name for f in handler.screenshot_session.glob('*.png')))

    def test_postapproval_verifying_without_input_waits_without_resubmitting(self):
        self.otp_mode, self.verify_behavior = 'totp', 'verifying_success'
        self.provider.return_value = KEYS[1]
        result, checkpoint, handler = self.run_flow(timeout=4)
        self.assertEqual(result, 'completed')
        self.assertEqual(self.responded, [1])
        self.assertEqual(self.submitted, [self.expected_code])
        checkpoint.assert_called_once()
        self.assertEqual(handler.attempts, 1)

    def test_verifying_timeout_preserves_review_without_second_code_or_approval(self):
        self.otp_mode, self.initial_challenge = 'totp', True
        self.verify_behavior = 'verifying_timeout'
        self.provider.return_value = KEYS[1]
        with self.assertRaisesRegex(ReviewRequired, '没有得到明确结果'):
            self.run_flow(timeout=0.4)
        self.assertEqual(self.submitted, [self.expected_code])
        self.assertEqual(self.responded, [])
        self.assertEqual(self.confirmed, 0)

    def test_verifying_then_explicit_wrong_code_allows_only_next_candidate(self):
        self.otp_mode, self.initial_challenge = 'totp', True
        self.verify_behavior = 'verifying_success'
        result, _, handler = self.run_flow(timeout=4)
        self.assertEqual(result, 'completed')
        self.assertEqual(self.submitted, [generate_totp(TotpCandidate(KEYS[0]), FIXED_TIME), self.expected_code])
        self.assertEqual(handler.attempts, 2)
        self.assertEqual(self.responded, [1])

    def test_verifying_then_blocked_stops_without_another_candidate(self):
        self.otp_mode, self.initial_challenge = 'totp', True
        self.verify_behavior = 'verifying_blocked'
        self.provider.return_value = KEYS[1]
        with self.assertRaisesRegex(ReviewRequired, '限制尝试'):
            self.run_flow(timeout=4)
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(self.responded, [])

    def test_close_control_response_timeout_does_not_block_worker(self):
        async def stalled_close(*args, **kwargs):
            await asyncio.sleep(60)
        started = time.monotonic()
        with patch.object(self.page._impl_obj, 'close', new=AsyncMock(side_effect=stalled_close)):
            with self.assertRaises(PlaywrightTimeout):
                bounded_browser_call(self.page, 'close', timeout=0.05)
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(self.page.is_closed())

    def test_unresponsive_2fa_frame_is_not_mistaken_for_verification_exit(self):
        async def stalled_evaluate(*args, **kwargs):
            await asyncio.sleep(60)
        handler = TwoFactorHandler(self.page, self.provider, 1, self.directory, screenshot_dir=self.directory/'screenshots')
        with patch.object(self.page.main_frame._impl_obj, 'evaluate', new=AsyncMock(side_effect=stalled_evaluate)), \
             patch('facebook_approval.bounded_browser_call', side_effect=lambda target, method, *args, **kwargs:
                   bounded_browser_call(target, method, *args, timeout=0.05, **kwargs)):
            self.assertEqual(handler.inspect()['kind'], 'unavailable')
            started = time.monotonic()
            with self.assertRaises(ReviewRequired):
                handler.stop('控制通道未返回')
            self.assertLess(time.monotonic() - started, 1)

    def test_verification_exit_on_wrong_business_does_not_click_respond(self):
        self.page.goto('https://fixture.invalid/requests?business_id=321')
        self.page.evaluate("""() => {
            const auth=document.createElement('div');auth.setAttribute('role','dialog');
            auth.innerText='Confirm it’s you with your authentication app. Verifying your code';
            document.body.append(auth);setTimeout(()=>auth.remove(),250);
        }""")
        with self.assertRaisesRegex(ReviewRequired,'业务 ID'):
            run_approval(self.page,{'id':1,'temp_email':'target@example.test'},MagicMock(),self.provider,
                         CONFIRM,'https://fixture.invalid/requests?business_id=123',timeout=1,diagnostics_dir=self.directory)
        self.assertEqual(self.responded,[])
        self.assertEqual(self.confirmed,0)
        self.provider.assert_not_called()

    def test_multiple_code_labels_require_review_without_filling(self):
        self.otp_mode,self.initial_challenge='ambiguous_labels',True
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.3)
        self.provider.assert_not_called()
        self.assertEqual(self.submitted,[])
        self.assertEqual(self.page.locator('#_dynamic_code_42').input_value(),'')

    def test_continue_stays_disabled_after_fill_reports_specific_reason(self):
        self.otp_mode,self.initial_challenge='stuck_continue',True
        self.provider.return_value=KEYS[1]
        with self.assertRaisesRegex(ReviewRequired,'Continue 未能启用'):
            self.run_flow(timeout=0.3)
        self.assertEqual(self.submitted,[])
        diagnostics='\n'.join(path.read_text(encoding='utf-8') for path in self.directory.glob('*/page-structure.json'))
        self.assertNotIn(self.expected_code,diagnostics)

    def test_2fa_steps_are_saved_in_task_environment_folder_with_input_masks(self):
        self.otp_mode='real_modal'
        self.provider.return_value=KEYS[1]
        with patch.object(self.page,'screenshot',wraps=self.page.screenshot) as screenshot:
            result,_,handler=self.run_flow()
        self.assertEqual(result,'completed')
        paths=list((self.directory / 'screenshots').rglob('*.png'))
        self.assertEqual(len(paths),5)
        for step in ('检测到验证页面','填写前','填写后','点击Continue后','验证页面退出'):
            self.assertTrue(any(step in path.name for path in paths),step)
        self.assertEqual(handler.screenshot_session.parent.name,'environment-test-env')
        self.assertEqual(handler.screenshot_session.parent.parent.name,'task-1')
        for call in screenshot.call_args_list:
            self.assertTrue(call.kwargs['mask'])
            self.assertIn('input,textarea',str(call.kwargs['mask'][0]))
        for path in paths:
            self.assertTrue(path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))

    def test_ordinary_approval_success_failure_and_review_do_not_screenshot(self):
        for scenario in ('success','no_match','needs_review'):
            with self.subTest(scenario=scenario):
                self.rows=[('other@example.test','Removed user')] if scenario=='no_match' else [('target@example.test','Removed user')]
                self.target_active=True
                self.remove_on_success=scenario!='needs_review'
                with patch.object(self.page,'screenshot',wraps=self.page.screenshot) as screenshot:
                    if scenario=='needs_review':
                        with self.assertRaises(ReviewRequired):self.run_flow(timeout=0.3)
                    else:self.run_flow()
                screenshot.assert_not_called()
        self.assertEqual(list(self.directory.rglob('*.png')),[])

    def test_2fa_rejection_and_timeout_have_step_screenshots(self):
        self.otp_mode='totp'
        self.expected_code='impossible'
        with self.assertRaises(ReviewRequired):self.run_flow(timeout=0.4)
        names=[path.name for path in (self.directory / 'screenshots').rglob('*.png')]
        for step in ('候选1-验证码错误','候选2-验证码错误','验证异常或超时'):
            self.assertTrue(any(step in name for name in names),step)
        self.assertFalse(list(self.directory.glob('task-*/page-*.png')))

    def test_later_approval_review_does_not_add_a_2fa_screenshot(self):
        self.otp_mode='real_modal'
        self.provider.return_value=KEYS[1]
        self.remove_on_success=False
        with self.assertRaises(ReviewRequired):self.run_flow(timeout=0.5)
        paths=list((self.directory / 'screenshots').rglob('*.png'))
        self.assertEqual(len(paths),5)
        self.assertFalse(any('异常或超时' in path.name for path in paths))

    def test_screenshot_io_failure_does_not_interrupt_2fa(self):
        self.otp_mode='real_modal'
        self.provider.return_value=KEYS[1]
        with patch.object(self.page,'screenshot',side_effect=OSError('disk unavailable')):
            result,_,_=self.run_flow()
        self.assertEqual(result,'completed')

    def test_loading_zero_count_is_not_a_loaded_empty_list(self):
        self.page.set_content('<div role="tab" aria-label="Needs review" aria-selected="true">Needs review 0</div><div role="progressbar">Loading</div>')
        self.assertFalse(scan_requests(self.page, "target@example.test")["ready"])

    def test_wrong_business_page_never_approves_even_with_matching_email(self):
        self.page.goto('https://fixture.invalid/requests?business_id=321')
        with self.assertRaisesRegex(ReviewRequired,'业务 ID'):
            run_approval(self.page,{'id':1,'temp_email':'target@example.test'},MagicMock(),self.provider,
                         CONFIRM,'https://fixture.invalid/requests?business_id=123',timeout=0.5,diagnostics_dir=self.directory)
        self.assertEqual(self.responded,[]);self.assertEqual(self.confirmed,0)

    def test_readonly_recovery_checks_presence_without_clicking_approval(self):
        for present in (True,False):
            with self.subTest(present=present):
                self.target_active=present
                self.page.goto('https://fixture.invalid/requests?business_id=123')
                result=verify_approval_result(self.page,{'id':1,'temp_email':'target@example.test'},self.provider,CONFIRM,
                    'https://fixture.invalid/requests?business_id=123',timeout=0.5)
                self.assertEqual(result,not present)
        self.assertEqual(self.responded,[]);self.assertEqual(self.confirmed,0)
        self.provider.assert_not_called()

    def test_otp_budget_is_persisted_before_any_code_is_filled(self):
        self.otp_mode,self.initial_challenge='real_modal',True
        self.provider.return_value=KEYS[1]
        saved=[]
        def persist(count):
            self.assertEqual(self.page.locator('#_dynamic_code_42').input_value(),'')
            saved.append(count)
        result,_,_=self.run_flow(attempt_budget={'attempts':0,'persist':persist})
        self.assertEqual(result,'completed');self.assertEqual(saved,[1])

    def test_diagnostics_redact_lowercase_and_grouped_known_secrets(self):
        grouped = ' '.join(KEYS[0][i:i+4].lower() for i in range(0,len(KEYS[0]),4))
        self.assertEqual(_redact('secret='+grouped, [KEYS[0]]), 'secret=[REDACTED]')

    def test_two_rejections_stop_and_diagnostics_do_not_include_keys_or_codes(self):
        self.otp_mode = "totp"
        self.expected_code = "impossible"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4)
        self.assertEqual(len(self.submitted), 2)
        diagnostics = '\n'.join(path.read_text(encoding="utf-8") for path in self.directory.glob("*/page-structure.json"))
        for secret in KEYS:
            self.assertNotIn(secret, diagnostics)
        for code in self.submitted:
            self.assertNotIn(code, diagnostics)

    def test_otp_submission_limit_is_shared_across_environment_attempts(self):
        budget={"attempts":0}
        self.otp_mode,self.expected_code="totp","impossible"
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4,attempt_budget=budget)
        self.assertEqual(budget['attempts'],2)
        self.expected_code=generate_totp(TotpCandidate(KEYS[1]),FIXED_TIME)
        with self.assertRaises(ReviewRequired):
            self.run_flow(timeout=0.4,attempt_budget=budget)
        self.assertEqual(len(self.submitted),2)

    def test_hidden_confirmation_is_not_success_when_request_remains(self):
        self.remove_on_success = False
        with self.assertRaises(ReviewRequired):
            self.run_flow()
        self.assertEqual(self.confirmed, 1)


if __name__ == "__main__":
    unittest.main()
