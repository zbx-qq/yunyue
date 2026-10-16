import base64
from dataclasses import asdict
import html
import io
import json
import pickle
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from playwright.sync_api import Locator, Error as PlaywrightError, sync_playwright

from account_creation import totp_setup as setup, webmail


FAKE_KEY = base64.b32encode(b'fictional setup seed').decode('ascii').rstrip('=')
FAKE_DISPLAY = ' '.join(FAKE_KEY[i:i + 4] for i in range(0, len(FAKE_KEY), 4))


class TotpSetupKeyTests(unittest.TestCase):
    def test_normalizes_without_printing_or_serializing_secret(self):
        key = setup.TotpSetupKey(FAKE_DISPLAY.lower().replace(' ', '\n\u00a0'))
        self.assertEqual(key.reveal(), FAKE_KEY)
        self.assertNotIn(FAKE_KEY, str(key))
        self.assertNotIn(FAKE_KEY, repr(key))
        self.assertFalse(hasattr(key, '__dict__'))
        result = webmail.WebmailLoginResult('fake-env', 'logged_in', totp_key_status='read', totp_setup_key=key)
        self.assertNotIn(FAKE_KEY, repr(result))
        self.assertNotIn(FAKE_KEY, repr(asdict(result)))
        with self.assertRaises(TypeError):
            json.dumps(asdict(result))
        with self.assertRaises(TypeError):
            pickle.dumps(key)

    def test_dynamic_lengths_are_validated_not_fixed_to_sample(self):
        for source in (b'fictional1', b'another fictional test seed'):
            value = base64.b32encode(source).decode('ascii').rstrip('=')
            self.assertEqual(setup.TotpSetupKey(value).reveal(), value)

    def test_invalid_characters_lengths_or_encoding_are_rejected_safely(self):
        for value in ('', 'SHORT', '0' * 32, 'A' * 129, 'A' * 17, 'A' * 25 + 'B', 'ß' * 16, None):
            with self.subTest(length=len(value) if isinstance(value, str) else None):
                with self.assertRaises(setup.TotpKeyReviewRequired) as caught:
                    setup.TotpSetupKey(value)
                self.assertNotIn(FAKE_KEY, str(caught.exception))


class TotpSetupPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline'))
        self.page = self.context.new_page()
        self.page.goto('https://accountscenter.facebook.com/password_and_security/two_factor/')

    def fixture(self, *, account='Example Surname • Facebook', title='Instructions for setup', key=FAKE_DISPLAY):
        self.page.set_content(f'''<!doctype html><body><script>window.actions=0;</script>
          <span>{FAKE_DISPLAY}</span><div role="button" onclick="actions++">Enter code</div>
          <div role="dialog" aria-modal="true" id="setup-dialog">
            <div>{html.escape(account)}</div><h2>{html.escape(title)}</h2>
            <h3>2. Scan this barcode/QR code or copy the key</h3>
            <div id="key-block"><div><div>
              <div id="key-row"><span>{html.escape(key)}</span></div>
              <div><span><div role="button" tabindex="0" onclick="actions++">Copy key</div></span></div>
            </div></div></div>
            <h3>3. Copy and enter 6-digit code</h3>
            <button onclick="actions++">Enter code</button>
          </div></body>''')

    def read(self, full_name='Example Surname'):
        return setup.read_totp_setup_key(self.page, full_name, timeout_ms=300)

    def test_scoped_adjacent_key_read_is_read_only_and_does_not_log_secret(self):
        self.fixture()
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            key = self.read()
            print(key)
        self.assertEqual(key.reveal(), FAKE_KEY)
        self.assertNotIn(FAKE_KEY, output.getvalue())
        self.assertNotIn(FAKE_DISPLAY, output.getvalue())
        self.assertEqual(self.page.evaluate('actions'), 0)
        self.assertTrue(self.page.get_by_role('button', name='Copy key').is_visible())

    def test_dynamic_name_and_unicode_whitespace(self):
        self.fixture(account='  Other\u00a0Surname · Facebook  ', key=FAKE_DISPLAY.lower().replace(' ', '\n'))
        self.assertEqual(self.read('other surname').reveal(), FAKE_KEY)

    def test_wrong_account_or_platform_is_not_read(self):
        for account in ('Other Surname • Facebook', 'Example Surname • Instagram', 'Example Surname Jr • Facebook'):
            with self.subTest(account=account):
                self.fixture(account=account)
                with patch.object(Locator, 'evaluate', side_effect=AssertionError('must not read key')) as extract:
                    with self.assertRaises(setup.TotpKeyReviewRequired):
                        self.read()
                    extract.assert_not_called()

    def test_wrong_origin_or_verification_page_stops(self):
        for url in ('https://other.example.test/', 'https://www.facebook.com/settings',
                    'https://accountscenter.facebook.com/checkpoint/'):
            with self.subTest(url=url):
                self.page.goto(url)
                self.fixture()
                with self.assertRaises(setup.TotpKeyReviewRequired):
                    self.read()
                self.assertEqual(self.page.evaluate('actions'), 0)

    def test_wrong_title_nonmodal_or_duplicate_window_stops(self):
        for change in ('title', 'modal', 'duplicate'):
            with self.subTest(change=change):
                self.fixture(title='Other setup' if change == 'title' else 'Instructions for setup')
                if change == 'modal':
                    self.page.locator('#setup-dialog').evaluate('e=>e.removeAttribute("aria-modal")')
                elif change == 'duplicate':
                    self.page.locator('#setup-dialog').evaluate('e=>document.body.appendChild(e.cloneNode(true))')
                with self.assertRaises(setup.TotpKeyReviewRequired):
                    self.read()

    def test_duplicate_copy_button_or_key_candidates_stop(self):
        for change in ('button', 'key'):
            with self.subTest(change=change):
                self.fixture()
                if change == 'button':
                    self.page.get_by_role('button', name='Copy key').evaluate('e=>e.parentNode.appendChild(e.cloneNode(true))')
                else:
                    self.page.locator('#key-row span').evaluate('e=>e.parentNode.appendChild(e.cloneNode(true))')
                with self.assertRaises(setup.TotpKeyReviewRequired):
                    self.read()
                self.assertEqual(self.page.evaluate('actions'), 0)

    def test_missing_or_invalid_adjacent_key_does_not_fall_back_to_unrelated_text(self):
        for key in ('', 'INVALID0!' * 4):
            with self.subTest(empty=not key):
                self.fixture(key=key)
                with self.assertRaises(setup.TotpKeyReviewRequired) as caught:
                    self.read()
                if key:
                    self.assertNotIn(key, str(caught.exception))
                self.assertEqual(self.page.evaluate('actions'), 0)

    def test_hidden_key_is_not_used(self):
        for attribute in ('hidden', 'aria-hidden'):
            with self.subTest(attribute=attribute):
                self.fixture()
                self.page.locator('#key-row span').evaluate('(e,a)=>e.setAttribute(a,"true")', attribute)
                with self.assertRaises(setup.TotpKeyReviewRequired):
                    self.read()

    def test_hidden_duplicate_key_and_copy_button_are_ignored(self):
        for attribute in ('hidden', 'aria-hidden'):
            with self.subTest(attribute=attribute):
                self.fixture()
                clone = '(e,a)=>{const copy=e.cloneNode(true);copy.setAttribute(a,"true");e.parentNode.appendChild(copy)}'
                self.page.locator('#key-row span').evaluate(clone, attribute)
                self.page.get_by_role('button', name='Copy key').evaluate(clone, attribute)
                self.assertEqual(self.read().reveal(), FAKE_KEY)

    def test_missing_enter_code_or_name_configuration_stops(self):
        self.fixture()
        self.page.locator('#setup-dialog button').evaluate('e=>e.remove()')
        with self.assertRaises(setup.TotpKeyReviewRequired):
            self.read()
        for name in ('', '  ', None):
            with self.subTest(name=name), self.assertRaises(setup.TotpKeyReviewRequired):
                self.read(name)

    def test_delayed_setup_window_waits_for_read_only_extraction(self):
        self.fixture()
        self.page.locator('#setup-dialog').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,50)}')
        self.assertEqual(self.read().reveal(), FAKE_KEY)
        self.assertEqual(self.page.evaluate('actions'), 0)

    def test_read_error_is_sanitized_and_has_no_click_fallback(self):
        self.fixture()
        with patch.object(Locator, 'evaluate', side_effect=PlaywrightError(FAKE_KEY)):
            with self.assertRaises(setup.TotpKeyReviewRequired) as caught:
                self.read()
        self.assertNotIn(FAKE_KEY, str(caught.exception))
        self.assertEqual(self.page.evaluate('actions'), 0)


if __name__ == '__main__':
    unittest.main()
