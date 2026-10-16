import html
import io
import json
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from account_creation import mail_invitation as invitations, webmail


def row(uid, business='Example team', sender='another@example.test', subject=None):
    return {'uid':uid,'sender':sender,'subject':subject or f'You’ve been invited to create a user profile by {business}'}


class InvitationPageTests(unittest.TestCase):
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
        self.mail_pages = [[row('fake-uid-73'),row('welcome',subject='Welcome')]]
        self.links = {}
        self.repeat_links = False
        self.expired = False
        self.inline_body = False
        self.target = '_blank'
        self.clicked_targets = []
        self.session_account = None
        self.context.route('**/*', self.route)

    def link(self, uid):
        return self.links.get(uid, f'https://www.facebook.com/chinabusinesses/userprofile/?token=fake-token-{uid}&id=123')

    def body(self, uid):
        link = f'<a href="{html.escape(self.link(uid),quote=True)}" target="{self.target}">Get&nbsp;started</a>'
        return '<div id=messagebody><h2>You have been invited to create a user profile</h2>' + link * (2 if self.repeat_links else 1) + '</div>'

    def mailbox(self):
        data = json.dumps(self.mail_pages)
        header = ('' if self.session_account is None else
                  '<div id="layout-sidebar"><div class="header"><span class="header-title username">'
                  + html.escape(self.session_account) + '</span></div></div>')
        inline = 'true' if self.inline_body else 'false'
        bodies = json.dumps({r['uid']:self.body(r['uid']) for items in self.mail_pages for r in items})
        return f'''<!doctype html><body class=task-mail>
        {header}
        <table id=messagelist-fixedcopy><tbody><tr class=message><td class=subject>
        <a href="/?_task=mail&_uid=fake-header">You’ve been invited to create a user profile by Wrong header</a></td></tr></tbody></table>
        <table id=messagelist><tbody></tbody></table><div id=preview></div>
        <script>
        const pages={data},bodies={bodies}; window.mailClicks=0;
        window.rcmail={{env:{{task:'mail',mailbox:'INBOX',current_page:1,pagecount:pages.length}},busy:false,
            list_mailbox(mbox,n){{this.env.mailbox=mbox;this.env.current_page=n;render(n);}}}};
        function render(n){{ const tb=document.querySelector('#messagelist tbody');tb.innerHTML='';
            for(const mail of pages[n-1]){{const tr=document.createElement('tr');tr.className='message';
                tr.id='dynamic-row-'+mail.uid;
                const td=document.createElement('td');td.className='subject';
                const sender=document.createElement('span');sender.title=mail.sender;sender.textContent=mail.sender;
                const span=document.createElement('span');span.className='subject';
                const a=document.createElement('a');a.href='/?_task=mail&_mbox=INBOX&_uid='+mail.uid+'&_action=show';
                a.textContent=mail.subject;span.append(a);td.append(sender,span);tr.append(td);tb.append(tr);
                td.onclick=e=>{{e.preventDefault();window.mailClicks++;rcmail.env.uid=mail.uid;
                    document.querySelector('#preview').innerHTML={inline} ? bodies[mail.uid] :
                        '<iframe id=messagecontframe src="/?_task=mail&_action=preview&_uid='+mail.uid+'"></iframe>';}};
            }} }} render(1);</script></body>'''

    def route(self, route):
        p = urlsplit(route.request.url)
        if p.hostname == 'webmail.fatjie.com':
            uid = parse_qs(p.query).get('_uid',[''])[0]
            body = self.body(uid) if uid else self.mailbox()
        elif p.hostname == 'www.facebook.com':
            self.clicked_targets.append(route.request.url)
            body = ('<body>Invitation expired</body>' if self.expired else
                    '<body><h1>Create new user profile</h1><input type=password></body>')
        else:
            body = '<body>Unexpected destination</body>'
        route.fulfill(status=200,content_type='text/html',body=body)

    def start(self):
        self.page.goto('https://webmail.fatjie.com/')

    def test_dynamic_sender_uid_and_frame_open_correct_link(self):
        self.start()
        result = invitations.open_profile_invitation(self.page,timeout_ms=1500)
        self.assertIn('fake-token-fake-uid-73',result.url)
        self.assertEqual(len(self.clicked_targets),1)
        self.assertEqual(self.page.evaluate('window.mailClicks'),1)
        self.assertFalse(result.is_closed())
        self.assertEqual(result.locator('input[type=password]').input_value(),'')

    def test_existing_matching_session_continues_to_invitation(self):
        self.session_account = 'example@example.test'
        credentials = webmail.credentials_from_config({
            'remark': self.session_account, 'email_password': 'fake-password'})
        status = webmail.login_webmail_page(self.page, credentials, timeout_ms=1500)
        self.assertEqual(status, 'already_logged_in')
        self.assertEqual(self.page.evaluate('window.mailClicks'), 0)
        result = invitations.open_profile_invitation(self.page, timeout_ms=1500)
        self.assertIn('fake-token-fake-uid-73', result.url)
        self.assertEqual(len(self.clicked_targets), 1)
        self.assertEqual(self.page.evaluate('window.mailClicks'), 1)

    def test_unrelated_emails_are_not_opened(self):
        self.mail_pages[0].insert(0,row('security',subject='Meta security notification'))
        self.start()
        invitations.open_profile_invitation(self.page,timeout_ms=1500)
        self.assertEqual(self.page.evaluate('window.mailClicks'),1)

    def test_multiple_subject_candidates_stop_before_opening(self):
        self.mail_pages = [[row('one'),row('two','Other team')]]
        self.start()
        with self.assertRaises(invitations.InvitationMailError) as caught:
            invitations.open_profile_invitation(self.page,timeout_ms=500)
        self.assertIn('多封',str(caught.exception))
        self.assertEqual(self.page.evaluate('window.mailClicks'),0)
        self.assertEqual(self.clicked_targets,[])

    def test_target_business_selects_exact_subject_suffix(self):
        self.mail_pages = [[row('one','Example team 2'),row('two','Example team 24')]]
        self.start()
        target = invitations.open_profile_invitation(self.page,target_business='Example team 24',timeout_ms=1500)
        self.assertIn('fake-token-two',target.url)

    def test_scan_pagination_and_restore_selected_page(self):
        self.mail_pages = [[row('one')],[row('welcome',subject='Welcome')]]
        self.start()
        target = invitations.open_profile_invitation(self.page,timeout_ms=1500)
        self.assertIn('fake-token-one',target.url)
        self.assertEqual(self.page.evaluate('rcmail.env.current_page'),1)

    def test_candidates_on_different_pages_are_ambiguous(self):
        self.mail_pages = [[row('one')],[row('two')]]
        self.start()
        with self.assertRaises(invitations.InvitationMailError):
            invitations.open_profile_invitation(self.page,timeout_ms=500)
        self.assertEqual(self.page.evaluate('window.mailClicks'),0)

    def test_same_link_multiple_anchors_is_clicked_only_once(self):
        self.repeat_links = True
        self.start()
        invitations.open_profile_invitation(self.page,timeout_ms=1500)
        self.assertEqual(len(self.clicked_targets),1)

    def test_invalid_domain_path_and_missing_tokens_are_not_clicked(self):
        for url in ('https://www.facebook.com.fake.example/chinabusinesses/userprofile/?token=fake&id=1',
                    'https://www.facebook.com/other/?token=fake&id=1',
                    'https://www.facebook.com/chinabusinesses/userprofile/?id=1'):
            self.links['fake-uid-73'] = url
            self.start()
            with self.subTest(url=url), self.assertRaises(invitations.InvitationMailError):
                invitations.open_profile_invitation(self.page,timeout_ms=300)
        self.assertEqual(self.clicked_targets,[])

    def test_expired_invitation_is_not_reported_as_registration_ready(self):
        self.expired = True
        self.start()
        with self.assertRaises(invitations.InvitationMailError) as caught:
            invitations.open_profile_invitation(self.page,timeout_ms=300)
        self.assertNotIn('fake-token',str(caught.exception))
        self.assertEqual(len(self.clicked_targets),1)

    def test_inline_message_and_same_tab_navigation(self):
        self.inline_body,self.target = True,'_self'
        self.start()
        result = invitations.open_profile_invitation(self.page,timeout_ms=1500)
        self.assertIs(result,self.page)
        self.assertEqual(len(self.clicked_targets),1)

    def test_missing_message_and_page_limit_stop(self):
        self.mail_pages = [[row('welcome',subject='Welcome')]]
        self.start()
        with self.assertRaises(invitations.InvitationMailError):
            invitations.open_profile_invitation(self.page,timeout_ms=300)
        self.mail_pages = [[row('one')],[row('two')]]
        self.start()
        with self.assertRaises(invitations.InvitationMailError):
            invitations.open_profile_invitation(self.page,max_pages=1,timeout_ms=300)
        self.assertEqual(self.page.evaluate('window.mailClicks'),0)


class InvitationCliTests(unittest.TestCase):
    def test_flag_is_forwarded_and_reports_opened_page(self):
        output = io.StringIO()
        with patch.object(webmail,'login_webmail_in_environment',return_value=webmail.WebmailLoginResult(
                'example-env','logged_in','opened')) as login,patch('sys.stdout',output):
            self.assertEqual(webmail.main(['--environment-id','example-env','--open-invitation',
                                          '--invitation-business','Example team']),0)
        login.assert_called_once_with('example-env',base_url=webmail.profiles.DEFAULT_BASE_URL,
                                      open_invitation=True,target_business='Example team')
        self.assertIn('尚未填写',output.getvalue())

    def test_invitation_error_does_not_print_secret_or_report_success(self):
        output = io.StringIO()
        with patch.object(webmail,'login_webmail_in_environment',side_effect=invitations.InvitationMailError(
                '存在多封邀请')),patch('sys.stdout',output):
            self.assertEqual(webmail.main(['--environment-id','example-env','--open-invitation']),4)
        self.assertNotIn('邮箱登录成功',output.getvalue())

    def test_business_requires_invitation_mode(self):
        with patch('sys.stderr',io.StringIO()),self.assertRaises(SystemExit):
            webmail.main(['--environment-id','example-env','--invitation-business','Example team'])


if __name__ == '__main__':
    unittest.main()
