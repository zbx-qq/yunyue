import base64
import io
import json
import unittest
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from account_creation import avatar_save, avatar_verification as visual
from account_creation.avatar_files import AvatarReviewRequired


def png(image):
    result = io.BytesIO()
    image.save(result, format='PNG')
    return result.getvalue()


def data_url(image):
    return 'data:image/png;base64,' + base64.b64encode(png(image)).decode()


def pattern():
    image = Image.new('RGB', (300, 300), 'darkblue')
    drawing = ImageDraw.Draw(image)
    drawing.ellipse((45, 30, 245, 240), fill='gold')
    drawing.rectangle((75, 95, 100, 120), fill='black')
    drawing.ellipse((175, 90, 200, 118), fill='black')
    drawing.line((110, 170, 175, 195), fill='red', width=12)
    return image


class AvatarPhotoTests(unittest.TestCase):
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
        self.original = 'https://www.facebook.com/example.surname'
        self.target = '/photo/?fbid=4173&set=a.7331'
        self.thumbnail_matches = False
        self.expanded = False
        self.photo = pattern()
        self.duplicate = False
        self.overlay = False
        self.no_image = False
        self.no_region = False
        self.broken_image = False
        self.redirect_id = False
        self.expected = visual.image_signature(png(pattern()))
        self.requests = []
        self.context.route('**/*', self.respond)

    def respond(self, route):
        path = urlsplit(route.request.url).path
        self.requests.append(route.request.url)
        body = self.photo_fixture() if path.rstrip('/') in {'/photo', '/photo.php'} else self.profile_fixture()
        route.fulfill(status=200, content_type='text/html', body=body)

    def profile_fixture(self):
        source = data_url(pattern() if self.thumbnail_matches else Image.new('RGB', (168, 168), 'red'))
        return f'''<!doctype html><body><h1>Example Surname</h1>
        <div role=button aria-label="Profile picture actions" aria-expanded="{'true' if self.expanded else 'false'}" tabindex=0>
          <svg width=168 height=168><image href="{source}" width=168 height=168 /></svg>
        </div>
        <div role=menu aria-label="Profile picture options for viewing and editing your photo" style="display:{'block' if self.expanded else 'none'}">
          <a role=menuitem href={json.dumps(self.target)}>See profile picture</a>
        </div>
        <script>
        function count(key){{localStorage.setItem(key,+(localStorage.getItem(key)||0)+1);}}
        const actions=document.querySelector('[role=button]');
        actions.onclick=()=>{{count('avatarClicks');const expanded=actions.getAttribute('aria-expanded')==='true';
            actions.setAttribute('aria-expanded',expanded?'false':'true');
            document.querySelector('[role=menu]').style.display=expanded?'none':'block';}};
        document.querySelector('a').onclick=()=>count('viewClicks');
        </script></body>'''

    def photo_fixture(self):
        width, height = self.photo.size
        source = 'data:image/png;base64,invalid' if self.broken_image else data_url(self.photo)
        image = '' if self.no_image else f'<img src="{source}" width={width} height={height}>'
        duplicate = f'<img src="{data_url(Image.new("RGB",self.photo.size,"red"))}" width={width} height={height}>' if self.duplicate else ''
        if self.overlay:
            contents = f'<div role=main><img src="{data_url(Image.new("RGB",(600,300),"red"))}" width=600 height=300></div><div role=dialog aria-label="Photo">{image}{duplicate}</div>'
        else:
            contents = f'<div {"" if self.no_region else "role=main"}>{image}{duplicate}</div>'
        redirect = "<script>history.replaceState({},'', '/photo/?fbid=99999')</script>" if self.redirect_id else ''
        return '<!doctype html><body>' + contents + redirect + '</body>'

    def verify(self):
        self.page.goto(self.original)
        avatar_save.verify_saved_avatar(self.page, self.expected, self.original, timeout_ms=350)

    def clicks(self):
        return self.page.evaluate("['avatarClicks','viewClicks'].map(k=>+(localStorage.getItem(k)||0))")

    def test_matching_thumbnail_does_not_open_menu_or_photo(self):
        self.thumbnail_matches = True
        self.verify()
        self.assertEqual(self.clicks(), [0, 0])
        self.assertFalse(any('/photo/' in request for request in self.requests))

    def test_unclear_thumbnail_uses_dynamic_photo_link_and_returns_to_profile(self):
        self.verify()
        self.assertEqual(self.clicks(), [1, 1])
        self.assertEqual(self.page.url, self.original)
        self.assertTrue(any('fbid=4173' in request for request in self.requests))
        self.assertFalse(self.page.is_closed())

    def test_already_expanded_menu_is_not_toggled(self):
        self.expanded = True
        self.verify()
        self.assertEqual(self.clicks(), [0, 1])

    def test_uncropped_rectangular_photo_is_matched_using_square_crop(self):
        self.photo = Image.new('RGB', (600, 300), 'purple')
        self.photo.paste(pattern(), (150, 0))
        self.verify()
        self.assertEqual(self.page.url, self.original)

    def test_photo_viewer_dialog_is_preferred_over_background_main(self):
        self.overlay = True
        self.verify()
        self.assertEqual(self.clicks(), [1, 1])

    def test_wrong_photo_content_is_not_success_and_page_is_retained(self):
        self.photo = Image.new('RGB', (300, 300), 'red')
        with self.assertRaises(AvatarReviewRequired):
            self.verify()
        self.assertIn('/photo/', self.page.url)
        self.assertEqual(self.clicks(), [1, 1])

    def test_external_photo_link_is_not_clicked(self):
        self.target = 'https://other.example.test/photo/?fbid=4173'
        with self.assertRaises(AvatarReviewRequired):
            self.verify()
        self.assertEqual(self.clicks(), [1, 0])
        self.assertFalse(any('other.example.test' in request for request in self.requests))

    def test_ambiguous_or_invalid_photo_id_is_not_clicked(self):
        self.target = '/photo/?fbid=4173&fbid=7331'
        with self.assertRaises(AvatarReviewRequired):
            self.verify()
        self.assertEqual(self.clicks(), [1, 0])

    def test_redirect_to_other_photo_is_not_accepted(self):
        self.redirect_id = True
        with self.assertRaises(AvatarReviewRequired):
            self.verify()
        self.assertEqual(self.clicks(), [1, 1])

    def test_multiple_large_images_are_not_guessed(self):
        self.duplicate = True
        with self.assertRaises(AvatarReviewRequired):
            self.verify()

    def test_missing_broken_or_unscoped_image_cannot_prove_success(self):
        self.no_image = True
        with self.assertRaises(AvatarReviewRequired):
            self.verify()

    def test_broken_full_photo_cannot_prove_success(self):
        self.broken_image = True
        with self.assertRaises(AvatarReviewRequired):
            self.verify()

    def test_unscoped_full_photo_cannot_prove_success(self):
        self.no_region = True
        with self.assertRaises(AvatarReviewRequired):
            self.verify()

    def test_small_matching_patch_in_other_photo_is_not_sufficient(self):
        self.photo = Image.new('RGB', (600, 300), 'red')
        self.photo.paste(pattern().resize((60, 60)), (270, 120))
        with self.assertRaises(AvatarReviewRequired):
            self.verify()


if __name__ == '__main__':
    unittest.main()
