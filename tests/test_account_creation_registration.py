import calendar
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from account_creation import profiles, profile_home, registration as reg, webmail


CONFIG = {'full_name':'Example Surname', 'remark':'example@example.test', 'email_password':'fake-mail-password'}


class RegistrationDataTests(unittest.TestCase):
    def test_name_split_and_shared_password(self):
        first, last, email, password = reg.registration_identity(CONFIG)
        self.assertEqual((first,last),('Example','Surname'))
        self.assertEqual(password,CONFIG['email_password'])
        self.assertEqual(email,CONFIG['remark'])

    def test_complex_name_and_missing_password_are_rejected(self):
        for config in ({**CONFIG,'full_name':'Single'}, {**CONFIG,'full_name':'First Middle Last'},
                       {**CONFIG,'email_password':''}):
            with self.subTest(config=config), self.assertRaises(profiles.ProfileValidationError):
                reg.registration_identity(config)

    def test_random_birthday_bounds_and_leap_days(self):
        for today in (date(2026,10,15),date(2024,2,29),date(2025,2,28),date(2025,3,1)):
            for choose in (lambda n:0, lambda n:n-1):
                with self.subTest(today=today), patch.object(reg.secrets,'randbelow',side_effect=choose):
                    birthday = reg.random_birthday(today)
                    self.assertTrue(25 <= reg.age_on(birthday,today) < 50)
            for _ in range(30):
                birthday = reg.random_birthday(today)
                self.assertTrue(25 <= reg.age_on(birthday,today) < 50)

    def test_birthday_reused_and_no_plain_credentials_stored(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reg.RegistrationState('example-environment',directory)
            first = state.prepare(CONFIG)
            again = reg.RegistrationState('example-environment',directory).prepare(CONFIG)
            self.assertEqual(first.birthday,again.birthday)
            text = state.path.read_text(encoding='utf-8')
            for secret in (CONFIG['full_name'],CONFIG['remark'],CONFIG['email_password']):
                self.assertNotIn(secret,text)
            self.assertNotIn(CONFIG['email_password'],repr(first))

    def test_submitting_and_submitted_checkpoints_block_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reg.RegistrationState('example-env',directory)
            state.prepare(CONFIG)
            state.checkpoint('submitting')
            with self.assertRaises(reg.RegistrationReviewRequired):
                reg.RegistrationState('example-env',directory).prepare(CONFIG)
            state.checkpoint('submitted_needs_review')
            with self.assertRaises(reg.RegistrationReviewRequired):
                reg.RegistrationState('example-env',directory).prepare(CONFIG)
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.checkpoint('submitting')

    def test_changed_identity_or_corrupt_state_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reg.RegistrationState('example-env',directory)
            state.prepare(CONFIG)
            with self.assertRaises(reg.RegistrationError):
                reg.RegistrationState('example-env',directory).prepare({**CONFIG,'full_name':'Other Surname'})
            state.path.write_text('invalid-json',encoding='utf-8')
            with self.assertRaises(reg.RegistrationError):
                reg.RegistrationState('example-env',directory).prepare(CONFIG)


class RegistrationPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.birthday_input = '<label for="dynamic-bday">Birthday</label><input id="dynamic-bday" placeholder="mm/dd/yyyy">'
        self.extra = ''
        self.email = 'example@example.test'
        self.corrupt_date = False
        self.context.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',body=self.fixture()))
        self.data = reg.RegistrationData('Example','Surname',CONFIG['remark'],CONFIG['email_password'],date(1990,2,3))
        self.checkpoints = []

    def fixture(self):
        return f'''<!doctype html><body><h1>Create new user profile</h1>
        <label for="different-last-id">Last name</label><input id="different-last-id" data-name=last required>
        <label for="different-first-id">First name</label><input id="different-first-id" data-name=first required>
        <label for="different-email-id">Email</label><input id="different-email-id" data-name=email disabled value="{self.email}">
        <label for="different-password-id">Password</label><input id="different-password-id" data-name=password type=password required>
        <input type=radio name=gender aria-labelledby=female-label value=1><span id=female-label>Female</span>
        <input type=radio name=gender aria-labelledby=male-label value=2><span id=male-label>Male</span>
        <input type=radio name=gender aria-labelledby=custom-label value=6><span id=custom-label>Custom</span>
        {self.birthday_input}{self.extra}
        <div role=button aria-disabled=true tabindex=0 id=send>Submit</div>
        <script>window.submitCount=0;window.events=[];
        function update(){{document.querySelector('#send').setAttribute('aria-disabled','false');}}
        document.addEventListener('input',update);document.addEventListener('change',update);
        document.querySelector('#send').onclick=()=>{{window.submitCount++;window.events.push('click');
            window.fields={{first:document.querySelector('[data-name=first]').value,
            last:document.querySelector('[data-name=last]').value,password:document.querySelector('[data-name=password]').value,
            gender:document.querySelector('input[name=gender]:checked').value}};}};
        if ({'true' if self.corrupt_date else 'false'}) document.querySelector('#dynamic-bday').onblur=()=>{{
            document.querySelector('#dynamic-bday').value='03/02/1990';}};
        </script></body>'''

    def start(self):
        self.page.goto('https://www.facebook.com/chinabusinesses/userprofile/?token=fake-token&id=123')

    def checkpoint(self,status):
        self.checkpoints.append(status)
        self.page.evaluate('(s)=>window.events.push(s)',status)

    def submit(self):
        return reg.fill_and_submit_profile(self.page,self.data,self.checkpoint,timeout_ms=500)

    def test_fills_custom_and_shared_password_then_submits_once(self):
        self.start()
        self.assertEqual(self.submit(),'submitted_needs_review')
        self.assertEqual(self.page.evaluate('window.fields'),{
            'first':'Example','last':'Surname','password':'fake-mail-password','gender':'6'})
        self.assertEqual(self.page.evaluate('window.events'),['submitting','click','submitted_needs_review'])
        self.assertEqual(self.page.get_by_label('Birthday').input_value(),'02/03/1990')
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('window.submitCount'),1)

    def test_submit_then_delayed_avatar_and_profile_navigation(self):
        self.start()
        self.page.evaluate('''() => {
            const submit=document.querySelector('#send');const original=submit.onclick;
            submit.onclick=()=>{original();setTimeout(()=>{
                history.pushState({},'', '/welcome');
                document.body.innerHTML=`<button aria-label="Your profile" aria-expanded="false">Avatar</button>
                    <div id=popup hidden><a href="/me/">Example Surname</a></div>`;
                const avatar=document.querySelector('button');
                avatar.onclick=()=>{avatar.setAttribute('aria-expanded','true');document.querySelector('#popup').hidden=false;};
                document.querySelector('a').onclick=e=>{e.preventDefault();history.pushState({},'', '/example.surname');
                    document.body.innerHTML='<h1>Example Surname</h1>';};
            },50);};
        }''')
        self.assertEqual(self.submit(),'submitted_needs_review')
        self.assertEqual(profile_home.open_own_profile(self.page,CONFIG['full_name'],timeout_ms=1000),'opened')
        self.assertEqual(self.page.evaluate('window.submitCount'),1)
        self.assertEqual(self.checkpoints,['submitting','submitted_needs_review'])

    def test_text_date_formats_are_detected_from_placeholder(self):
        for hint,expected in (('dd/mm/yyyy','03/02/1990'),('yyyy-mm-dd','1990-02-03'),
                              ('dd.mm.yyyy','03.02.1990'),('yyyy/mm/dd','1990/02/03')):
            self.page.close()
            self.page=self.context.new_page()
            self.birthday_input=f'<label for="dynamic-bday">Birthday</label><input id="dynamic-bday" placeholder="{hint}">'
            self.start()
            self.submit()
            self.assertEqual(self.page.get_by_label('Birthday').input_value(),expected)

    def test_native_date_input_uses_iso(self):
        self.birthday_input='<label for="dynamic-bday">Birthday</label><input id="dynamic-bday" type=date>'
        self.start()
        self.submit()
        self.assertEqual(self.page.get_by_label('Birthday').input_value(),'1990-02-03')

    def test_text_birthday_normalized_to_english_month_on_blur(self):
        self.start()
        self.page.get_by_label('Birthday').evaluate('''e=>e.onblur=()=>{
          const [m,d,y]=e.value.split('/').map(Number);
          e.value=new Date(y,m-1,d).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
        }''')
        self.assertEqual(self.submit(), 'submitted_needs_review')
        self.assertEqual(self.page.get_by_label('Birthday').input_value(), 'Feb 3, 1990')
        self.assertEqual(self.page.evaluate('window.submitCount'), 1)
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review'])

    def normalized_birthday(self, value, *, change_hint=False):
        self.page.close()
        self.page = self.context.new_page()
        self.start()
        self.page.get_by_label('Birthday').evaluate('''(e, settings)=>e.onblur=()=>{
          e.value=settings.value;
          if(settings.changeHint) e.setAttribute('placeholder','Date');
        }''', {'value': value, 'changeHint': change_hint})

    def test_unambiguous_normalized_dates_and_changed_placeholder_are_supported(self):
        for value in ('February 3, 1990', '3 Feb 1990', 'fEb 03, 1990', '1990-02-03', 'Feb\u00a03, 1990'):
            with self.subTest(value=value):
                self.normalized_birthday(value, change_hint=True)
                self.assertEqual(self.submit(), 'submitted_needs_review')
                self.assertEqual(self.page.evaluate('window.submitCount'), 1)

    def test_different_normalized_birthday_still_stops_before_submit(self):
        for value in ('Mar 2, 1990', 'Feb 3, 1991', '1990-03-02'):
            with self.subTest(value=value):
                self.normalized_birthday(value)
                with self.assertRaisesRegex(reg.RegistrationError, '不一致'):
                    self.submit()
                self.assertEqual(self.page.evaluate('window.submitCount'), 0)
        self.assertEqual(self.checkpoints, [])

    def test_invalid_or_unknown_normalized_birthday_stops_before_submit(self):
        for value in ('Feb 30, 1990', 'Unknown 3, 1990', 'Feb 3, 90', '', 'Tomorrow'):
            with self.subTest(value=value):
                self.normalized_birthday(value)
                with self.assertRaisesRegex(reg.RegistrationError, '无法识别'):
                    self.submit()
                self.assertEqual(self.page.evaluate('window.submitCount'), 0)
        self.assertEqual(self.checkpoints, [])

    def test_english_readback_is_independent_of_python_month_locale(self):
        self.normalized_birthday('Feb 3, 1990')
        with patch.object(reg.calendar, 'month_abbr', ['unused'] * 13), patch.object(reg.calendar, 'month_name', ['unused'] * 13):
            self.assertEqual(self.submit(), 'submitted_needs_review')

    def test_separate_date_controls_use_labels_even_when_order_reversed(self):
        months=''.join(f'<option value="{n-1}">{calendar.month_name[n]}</option>' for n in range(1,13))
        self.birthday_input=f'''<label for=day>Day</label><input id=day>
            <label for=month>Month</label><select id=month>{months}</select>
            <label for=year>Year</label><input id=year>'''
        self.start()
        self.submit()
        self.assertEqual(self.page.get_by_label('Month').input_value(),'1')
        self.assertEqual(self.page.get_by_label('Day',exact=True).input_value(),'3')
        self.assertEqual(self.page.get_by_label('Year').input_value(),'1990')

    def test_unknown_date_format_stops_without_submit(self):
        self.birthday_input='<label for="dynamic-bday">Birthday</label><input id="dynamic-bday" placeholder="Enter a date">'
        self.start()
        with self.assertRaises(reg.RegistrationError):
            self.submit()
        self.assertEqual(self.page.evaluate('window.submitCount'),0)
        self.assertEqual(self.checkpoints,[])

    def test_swapped_date_on_blur_is_detected(self):
        self.corrupt_date=True
        self.start()
        with self.assertRaises(reg.RegistrationError):
            self.submit()
        self.assertEqual(self.page.evaluate('window.submitCount'),0)

    def test_wrong_email_stops_before_password_fill(self):
        self.email='other@example.test'
        self.start()
        with self.assertRaises(reg.RegistrationError):
            self.submit()
        self.assertEqual(self.page.get_by_label('Password').input_value(),'')
        self.assertEqual(self.page.evaluate('window.submitCount'),0)

    def test_additional_required_custom_field_prevents_submit(self):
        self.extra='<label for=pronoun>Pronoun</label><input id=pronoun required>'
        self.start()
        with self.assertRaises(reg.RegistrationError):
            self.submit()
        self.assertEqual(self.page.evaluate('window.submitCount'),0)

    def test_checkpoint_failure_prevents_submit(self):
        self.start()
        def fail(status):raise reg.RegistrationError('无法写入检查点')
        with self.assertRaises(reg.RegistrationError):
            reg.fill_and_submit_profile(self.page,self.data,fail,timeout_ms=500)
        self.assertEqual(self.page.evaluate('window.submitCount'),0)

    def test_post_click_checkpoint_failure_requires_review(self):
        self.start()
        def fail_after(status):
            if status=='submitted_needs_review':raise reg.RegistrationError('无法写入')
        with self.assertRaises(reg.RegistrationReviewRequired) as caught:
            reg.fill_and_submit_profile(self.page,self.data,fail_after,timeout_ms=500)
        self.assertEqual(self.page.evaluate('window.submitCount'),1)
        self.assertNotIn(CONFIG['email_password'],str(caught.exception))


class RegistrationCliTests(unittest.TestCase):
    def test_submit_flag_runs_invitation_and_reports_submission_not_created_account(self):
        output=io.StringIO()
        with patch.object(webmail,'registration_identity'),patch.object(webmail,'login_webmail_in_environment',
                return_value=webmail.WebmailLoginResult('example-env','logged_in','opened','submitted_needs_review')) as login,patch('sys.stdout',output):
            self.assertEqual(webmail.main(['--environment-id','example-env','--submit-profile']),0)
        login.assert_called_once_with('example-env',base_url=profiles.DEFAULT_BASE_URL,
                                      open_invitation=True,target_business=None,submit_profile=True)
        self.assertIn('已点击 Submit',output.getvalue())
        self.assertNotIn('尚未填写',output.getvalue())

    def test_invalid_full_name_stops_before_creating_environment(self):
        with patch.object(profiles,'PROFILE_CONFIG',{**CONFIG,'full_name':''}),patch.object(
                profiles,'create_profile_from_config') as create,patch('sys.stdout',io.StringIO()):
            self.assertEqual(webmail.main(['--create-and-login','--submit-profile']),2)
        create.assert_not_called()

    def test_review_status_does_not_retry(self):
        with patch.object(webmail,'registration_identity'),patch.object(webmail,'login_webmail_in_environment',
                side_effect=reg.RegistrationReviewRequired('需要核查')) as login,patch('sys.stdout',io.StringIO()):
            self.assertEqual(webmail.main(['--environment-id','example-env','--submit-profile']),6)
        login.assert_called_once()


if __name__=='__main__':
    unittest.main()
