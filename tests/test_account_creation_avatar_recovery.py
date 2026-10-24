import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from playwright.sync_api import sync_playwright

from account_creation.avatar_files import AvatarReviewRequired
from account_creation.avatar_save import dismiss_idle_avatar_picker, cancel_failed_upload
from account_creation.workflow import Workflow
from account_creation.workflow_state import WorkflowState


HTML = '''<html><style>
#background {height:500px;} #picker {position:fixed;inset:0;background:#ddd;z-index:10;}
</style><body><div id="background" aria-hidden="true"><main>
<h1>Example Person</h1><button aria-label="Profile picture actions">Picture</button>
<button aria-label="Your profile" onclick="window.nav++">Profile</button>
</main></div><div id="picker" role="dialog" aria-label="Choose profile picture" aria-modal="true">
<h2>Choose profile picture</h2><button aria-label="Close" onclick="window.pickerCloses++;
 if(!window.keepOpen) setTimeout(()=>{document.querySelector('#picker').remove();
 document.querySelector('#background').removeAttribute('aria-hidden');},120)">Close</button>
<button onclick="window.uploads++">Upload photo</button><input type="file" accept="image/*">
<button>Add Frame</button></div><script>window.pickerCloses=0;window.nav=0;window.uploads=0;</script></body></html>'''


class AvatarRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(content_type='text/html', body=HTML))
        self.page = self.context.new_page()
        self.page.goto('https://www.facebook.com/profile.php?id=123')
        self.store = Mock()
        self.store.state.return_value = {'status': 'cancelled'}
        self.reservation = object()

    def recover(self, **kwargs):
        return dismiss_idle_avatar_picker(self.page, 'Example Person', self.reservation, self.store,
                                          timeout_ms=kwargs.get('timeout_ms', 1000))

    def install_discard(self, *, show=True):
        self.page.evaluate('''() => {
            window.discards=0;
            window.showDiscard=()=>{
                document.querySelector('#picker').setAttribute('aria-hidden','true');
                const d=document.createElement('div');d.id='discard';d.setAttribute('role','dialog');
                d.setAttribute('aria-label','Discard Changes');d.setAttribute('aria-modal','true');
                d.style='position:fixed;inset:0;background:white;z-index:20';
                d.innerHTML='<p>Are you sure you want to discard your changes?</p><button>Discard</button><button>Cancel</button>';
                d.querySelector('button').onclick=()=>{window.discards++;
                    if(!window.keepDiscard)setTimeout(()=>{document.querySelector('#picker').remove();d.remove();
                    document.querySelector('#background').removeAttribute('aria-hidden');},100);};
                document.body.appendChild(d);
            };
        }''')
        if show:
            self.page.evaluate('window.showDiscard()')

    def test_legacy_cancelled_record_finishes_known_discard_without_upload_or_save(self):
        self.install_discard()
        self.assertTrue(self.recover())
        self.assertEqual(self.page.evaluate('[window.discards,window.uploads,window.nav]'), [1, 0, 0])
        self.assertEqual(self.page.get_by_role('dialog', include_hidden=True).count(), 0)
        self.store.checkpoint.assert_not_called()

    def test_legacy_discard_with_save_evidence_is_preserved(self):
        self.install_discard()
        self.store.state.return_value = {'status': 'cancelled', 'expected_signature': 'existing-save-evidence'}
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.assertEqual(self.page.evaluate('window.discards'), 0)

    def test_discard_returning_to_idle_picker_closes_it_before_continuing(self):
        self.install_discard()
        self.page.locator('#discard button').first.evaluate('''e=>e.onclick=()=>{
            window.discards++;document.querySelector('#discard').remove();
            const p=document.querySelector('#picker');p.removeAttribute('aria-hidden');
            p.innerHTML='<button>Upload photo</button><input type=file><button aria-label="Close">Close</button>';
            p.querySelector('[aria-label=Close]').onclick=()=>{window.pickerCloses++;p.remove();
                document.querySelector('#background').removeAttribute('aria-hidden');};
        }''')
        self.assertTrue(self.recover())
        self.assertEqual(self.page.evaluate('[window.discards,window.pickerCloses]'), [1, 1])

    def test_cancel_waits_for_discard_and_actual_dialog_removal_before_checkpoint(self):
        self.install_discard(show=False)
        self.page.locator('#picker').evaluate('''e=>{const b=document.createElement('button');b.textContent='Cancel';
            b.onclick=window.showDiscard;e.appendChild(b);}''')
        self.store.checkpoint.side_effect = lambda *a, **kw: self.assertEqual(
            self.page.get_by_role('dialog', include_hidden=True).count(), 0)
        cancel_failed_upload(self.page, self.reservation, self.store, timeout_ms=1000)
        self.assertEqual(self.page.evaluate('window.discards'), 1)
        self.store.checkpoint.assert_called_once_with(self.reservation, 'cancelled', confirmed_failure=False)

    def test_discard_timeout_does_not_reclick_or_write_cancel_checkpoint(self):
        self.install_discard()
        self.page.evaluate('window.keepDiscard=true')
        with self.assertRaises(AvatarReviewRequired):
            self.recover(timeout_ms=160)
        with self.assertRaises(AvatarReviewRequired):
            self.recover(timeout_ms=160)
        self.assertEqual(self.page.evaluate('window.discards'), 1)
        self.store.checkpoint.assert_not_called()

    def test_other_discard_message_is_not_accepted(self):
        self.install_discard()
        self.page.locator('#discard p').evaluate("e=>e.textContent='Unrelated changes'")
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.assertEqual(self.page.evaluate('window.discards'), 0)

    def test_idle_picker_closes_and_waits_before_returning_without_touching_upload(self):
        self.assertTrue(self.recover())
        self.assertEqual(self.page.locator('#picker').count(), 0)
        self.assertEqual(self.page.evaluate('[window.pickerCloses,window.nav,window.uploads]'), [1, 0, 0])
        self.store.checkpoint.assert_not_called()

    def test_active_upload_preview_or_save_is_never_closed(self):
        for status in ('uploading', 'preview_ready', 'saving', 'saved'):
            with self.subTest(status=status):
                self.store.state.return_value = {'status': status}
                self.assertFalse(self.recover())
        self.assertEqual(self.page.evaluate('window.pickerCloses'), 0)

    def test_wrong_profile_is_not_closed(self):
        self.page.locator('h1').evaluate("e=>e.textContent='Other Person'")
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.assertEqual(self.page.evaluate('window.pickerCloses'), 0)

    def test_selected_file_or_save_control_prevents_idle_classification(self):
        self.page.locator('input').set_input_files({'name': 'fixture.png', 'mimeType': 'image/png', 'buffer': b'fixture'})
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.page.locator('input').set_input_files([])
        self.page.locator('#picker').evaluate("e=>e.insertAdjacentHTML('beforeend','<button>Save</button>')")
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.assertEqual(self.page.evaluate('window.pickerCloses'), 0)

    def test_ambiguous_modal_is_not_closed(self):
        self.page.locator('body').evaluate("e=>e.insertAdjacentHTML('beforeend','<div role=dialog>Other</div>')")
        with self.assertRaises(AvatarReviewRequired):
            self.recover()
        self.assertEqual(self.page.evaluate('window.pickerCloses'), 0)

    def test_close_timeout_keeps_state_and_does_not_click_again(self):
        self.page.evaluate('window.keepOpen=true')
        with self.assertRaises(AvatarReviewRequired) as failure:
            self.recover(timeout_ms=180)
        self.assertEqual(failure.exception.diagnostic.stage, 'profile_entry')
        self.assertEqual(failure.exception.diagnostic.reason, 'ui_obscured')
        with self.assertRaises(AvatarReviewRequired):
            self.recover(timeout_ms=180)
        self.assertEqual(self.page.evaluate('window.pickerCloses'), 1)
        self.store.checkpoint.assert_not_called()

    def test_missing_picker_does_nothing(self):
        self.page.locator('#picker').evaluate('e=>e.remove()')
        self.assertFalse(self.recover())
        self.store.state.assert_not_called()

    def test_workflow_restores_same_profile_without_blocked_navigation_or_re_registering(self):
        with tempfile.TemporaryDirectory() as directory:
            state = WorkflowState('fixture-env', 'a' * 64, directory=directory)
            state.mark('profile')
            state.mark('avatar', 'attempting')
            registration = SimpleNamespace(record={'status': 'profile_home_opened', 'identity': 'a' * 64},
                                           confirm_existing_profile=Mock())
            operations = Mock()
            runner = Workflow('fixture-env', registration,
                              SimpleNamespace(first_name='Example', last_name='Person'),
                              self.store, Mock(), operations, base_url='http://localhost:50325', api_key='fixture', state=state)
            runner.avatar = self.reservation
            runner._remember_password = Mock()
            self.assertIs(runner._recover_registration(self.context), self.page)
            self.assertEqual(state.status('profile'), 'done')
            self.assertEqual(state.status('avatar'), 'attempting')
            operations.open_own_profile.assert_not_called()
            operations.fill_and_submit_profile.assert_not_called()
            registration.confirm_existing_profile.assert_called_once()


if __name__ == '__main__':
    unittest.main()
