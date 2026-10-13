"""持久化检查点失败时，真实本地表单不能发出 Save 或 Done 点击。"""
import unittest
from unittest.mock import Mock
from playwright.sync_api import sync_playwright
from billing.card_details import fill_card_details, click_card_save, click_card_done
from test_billing_card_details import FIXTURE


class CheckpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.route('**/*',lambda route:route.abort())
        self.page.set_content(FIXTURE)
        self.targets = dict(name_on_card='Example Name',card_number='4'+'1'*15,expiry='12/30',cvv='000')
        fill_card_details(self.page,self.targets)

    def test_failed_checkpoint_blocks_save(self):
        checkpoint = Mock(side_effect=RuntimeError('temporary database unavailable'))
        with self.assertRaises(RuntimeError):
            click_card_save(self.page,self.targets,timeout=.5,before_click=checkpoint)
        checkpoint.assert_called_once()
        self.assertEqual(self.page.evaluate('window.saves'),0)

    def test_failed_checkpoint_blocks_done_after_one_save(self):
        self.page.evaluate('''() => {window.doneClicks=0;
        document.querySelector('[role=dialog] button').onclick=function(){
          window.saves++;this.closest('[role=dialog]').hidden=true;
          document.body.insertAdjacentHTML('beforeend', '<div role="dialog"><button onclick="window.doneClicks++">Done</button></div>');
        };}''')
        submission = click_card_save(self.page,self.targets,timeout=1)
        checkpoint = Mock(side_effect=RuntimeError('temporary database unavailable'))
        with self.assertRaises(RuntimeError):
            click_card_done(self.page,submission,timeout=.5,before_click=checkpoint)
        checkpoint.assert_called_once()
        self.assertEqual(self.page.evaluate('window.saves'),1)
        self.assertEqual(self.page.evaluate('window.doneClicks'),0)
