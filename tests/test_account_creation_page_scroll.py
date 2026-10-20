import unittest

from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation.page_scroll import find_with_top_retry, keep_profile_at_top
from account_creation.two_factor_dom import active_elements


class MissingButtonScrollTests(unittest.TestCase):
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
        self.page.goto('https://www.facebook.com/example-profile')
        self.page.set_content('''<!doctype html><style>html{scroll-behavior:smooth}</style>
          <div style="height:1000px"></div><main id="profile" style="height:150px;overflow-y:auto">
            <div id="entry"></div><div style="height:1000px"></div></main>
          <aside id="side" style="height:100px;overflow-y:auto"><div style="height:500px"></div></aside>
          <div style="height:1000px"></div><script>
            window.scrollTo({top:500,behavior:'instant'});profile.scrollTop=150;side.scrollTop=100;
            window.resets=0;const originalScroll=window.scrollTo.bind(window);
            window.scrollTo=(...args)=>{resets++;originalScroll(...args)};
          </script>''')
        self.target = active_elements(self.page.get_by_role('button', name='Add cover photo', exact=True))

    def test_missing_button_appears_after_one_top_reset_including_internal_scroll(self):
        self.page.evaluate('''() => {const render=()=>{
            if(window.scrollY===0 && profile.scrollTop===0)
              entry.innerHTML='<button>Add cover photo</button>';
          };window.addEventListener('scroll',render);profile.addEventListener('scroll',render);}''')
        result = find_with_top_retry(self.page, self.target, timeout_ms=500)
        self.assertEqual(result.count(), 1)
        self.assertEqual(self.page.evaluate('[resets,window.scrollY,profile.scrollTop,side.scrollTop]'), [1, 0, 0, 100])

    def test_existing_or_duplicate_button_does_not_reset_scroll(self):
        for count in (1, 2):
            self.page.locator('#entry').evaluate('(e,n)=>e.innerHTML="<button>Add cover photo</button>".repeat(n)', count)
            before = self.page.evaluate('[resets,window.scrollY,profile.scrollTop]')
            self.assertEqual(find_with_top_retry(self.page, self.target, timeout_ms=300).count(), count)
            self.assertEqual(self.page.evaluate('[resets,window.scrollY,profile.scrollTop]'), before)
        self.assertEqual(self.page.evaluate('resets'), 0)

    def test_delayed_loading_before_retry_does_not_reset_scroll(self):
        self.page.evaluate('setTimeout(()=>entry.innerHTML="<button>Add cover photo</button>",25)')
        self.assertEqual(find_with_top_retry(self.page, self.target, timeout_ms=500).count(), 1)
        self.assertEqual(self.page.evaluate('resets'), 0)

    def test_still_missing_after_reset_stops_without_another_reset(self):
        with self.assertRaises(PlaywrightTimeout):
            find_with_top_retry(self.page, self.target, timeout_ms=300)
        self.assertEqual(self.page.evaluate('resets'), 1)

    def test_changed_page_stops_before_reset(self):
        self.page.evaluate("setTimeout(()=>history.pushState({},'', '/checkpoint/verify'),25)")
        with self.assertRaises(ValueError):
            find_with_top_retry(self.page, self.target, timeout_ms=300)
        self.assertEqual(self.page.evaluate('resets'), 0)


class KeepProfileTopTests(unittest.TestCase):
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
        self.html = '''<!doctype html><style>body{width:2000px;height:3000px}
          #outer{height:300px;overflow:auto}main{height:200px;overflow:auto}
          .tall{height:1000px}#side,#modal{height:100px;overflow:auto}</style>
          <div id=outer><main id=profile><div class=tall></div></main><div class=tall></div></div>
          <aside id=side><div class=tall></div></aside>
          <div role=dialog id=modal><div class=tall></div></div>
          <script>window.scrollTo(60,500);outer.scrollTop=120;profile.scrollTop=140;
          side.scrollTop=80;modal.scrollTop=70;</script>'''
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=self.html))
        self.page = self.context.new_page()
        self.url = 'https://www.facebook.com/example-profile'
        self.page.goto(self.url)

    def positions(self):
        return self.page.evaluate('[scrollY,outer.scrollTop,profile.scrollTop,scrollX,side.scrollTop,modal.scrollTop]')

    def drift(self):
        self.page.evaluate('''() => {window.scrollTo(60,500);outer.scrollTop=120;profile.scrollTop=140;}''')
        self.page.wait_for_timeout(70)

    def test_keeps_document_and_main_ancestors_top_preserves_modal_and_sidebar(self):
        @keep_profile_at_top()
        def operation(page):
            self.assertEqual(self.positions(), [0, 0, 0, 60, 80, 70])
            page.locator('#profile').evaluate('e=>e.setAttribute("aria-hidden","true")')
            self.drift()
            self.assertEqual(self.positions(), [0, 0, 0, 60, 80, 70])
        operation(self.page)
        self.drift()
        self.assertGreater(self.positions()[0], 0)
        self.assertGreater(self.positions()[2], 0)

    def test_reload_and_replaced_main_are_kept_top_without_extra_navigation(self):
        @keep_profile_at_top()
        def operation(page):
            page.reload(wait_until='domcontentloaded')
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
            page.evaluate('''() => {profile.outerHTML='<main id=profile><div class=tall></div></main>';}''')
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
            page.evaluate('''() => {profile.id='retired';retired.hidden=true;
                outer.insertAdjacentHTML('afterbegin','<main id=profile><div class=tall></div></main>');}''')
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
        operation(self.page)
        self.assertEqual(self.page.url, self.url)
        self.assertEqual(self.page.evaluate(
            'Object.keys(window).filter(k=>k.startsWith("__account_creation_profile_top_")).length'), 0)

    def test_photo_viewer_pauses_guard_and_returned_profile_is_held_again(self):
        @keep_profile_at_top()
        def operation(page):
            page.evaluate("history.pushState({},'', '/photo.php?fbid=123')")
            self.drift()
            self.assertGreater(self.positions()[0], 0)
            page.goto(self.url, wait_until='domcontentloaded')
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
        operation(self.page)

    def test_exception_releases_guard_without_masking_business_failure(self):
        @keep_profile_at_top()
        def operation(page):
            raise RuntimeError('offline business failure')
        with self.assertRaisesRegex(RuntimeError, 'offline business failure'):
            operation(self.page)
        self.drift()
        self.assertGreater(self.positions()[0], 0)
        self.assertFalse(hasattr(self.page, '_account_creation_profile_top'))

    def test_nested_entry_does_not_release_outer_guard_or_leave_it_on_next_page(self):
        @keep_profile_at_top()
        def inner(page):
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
        @keep_profile_at_top()
        def outer(page):
            inner(page)
            self.drift()
            self.assertEqual(self.positions()[:3], [0, 0, 0])
        outer(self.page)
        self.page.goto(self.url)
        self.drift()
        self.assertGreater(self.positions()[0], 0)

    def test_failed_initial_top_check_stops_before_operation_and_cleans_up(self):
        self.page.evaluate('''() => {window.scrollTo=()=>{};
            document.scrollingElement.scrollTo=()=>{};}''')
        called = []
        @keep_profile_at_top()
        def operation(page):
            called.append(True)
        with self.assertRaisesRegex(ValueError, '保持主页顶部'):
            operation(self.page)
        self.assertEqual(called, [])
        self.assertFalse(hasattr(self.page, '_account_creation_profile_top'))
