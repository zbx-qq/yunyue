import base64
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import avatar_files as files, avatar_upload as upload, avatar_verification as visual
from account_creation.avatar_save import preview_signature, verify_saved_avatar


def drawing(color='navy'):
    image = Image.new('RGB', (300, 300), color)
    pen = ImageDraw.Draw(image)
    pen.ellipse((65, 45, 240, 235), fill='gold')
    pen.rectangle((95, 100, 118, 125), fill='black')
    pen.ellipse((180, 100, 205, 122), fill='black')
    pen.line((115, 178, 180, 194), fill='brown', width=10)
    pen.polygon([(0, 260), (150, 225), (300, 290), (300, 300), (0, 300)], fill='green')
    return image


def png(image):
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


class AvatarVisualTests(unittest.TestCase):
    def test_resize_and_jpeg_compression_still_match(self):
        picture = drawing()
        expected = visual.image_signature(png(picture))
        buffer = io.BytesIO()
        picture.resize((168, 168)).save(buffer, format='JPEG', quality=75)
        self.assertTrue(visual.signatures_match(expected, visual.image_signature(buffer.getvalue())))

    def test_different_color_or_picture_does_not_match(self):
        expected = visual.image_signature(png(drawing()))
        for image in (Image.new('RGB', (168, 168), 'red'), drawing().transpose(Image.Transpose.FLIP_LEFT_RIGHT)):
            self.assertFalse(visual.signatures_match(expected, visual.image_signature(png(image))))

    def test_signature_contains_features_not_images_or_urls(self):
        signature = visual.image_signature(png(drawing()))
        self.assertEqual(set(json.loads(signature)), {'version', 'horizontal', 'vertical', 'mean', 'std'})
        for value in ('https:', 'data:image', 'buffer'):
            self.assertNotIn(value, signature)
        for value in (None, '{}', '[]', '{"version":1}', 'not json'):
            with self.assertRaises(ValueError):
                visual.parse_signature(value)


class AvatarSavePageTests(unittest.TestCase):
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
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.images = self.root / 'images'
        self.images.mkdir()
        drawing().save(self.images / '1.png')
        drawing('purple').save(self.images / '2.png')
        self.store = files.AvatarStore(self.images, self.root / 'avatars.sqlite3')
        self.reservation = self.store.reserve('example-env')
        self.options = {}
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=self.fixture(route.request.url)))
        self.page = self.context.new_page()

    def fixture(self, url=None):
        if url is not None and urlsplit(url).path.rstrip('/') == '/photo':
            return '''<!doctype html><body><main role=main><img width=300 height=300></main>
                <script>document.querySelector('img').src=localStorage.getItem('savedPhoto');
                localStorage.setItem('viewedPhotos',+(localStorage.getItem('viewedPhotos')||0)+1);</script></body>'''
        old = 'data:image/png;base64,' + base64.b64encode(png(Image.new('RGB', (168, 168), 'red'))).decode()
        return '''<!doctype html><body><h1>Example Surname</h1>
        <div role=button aria-label="Profile picture actions" aria-expanded=false tabindex=0 style="width:168px;height:168px">
          <svg aria-label="Profile picture actions" role=img width=168 height=168><image width=168 height=168 preserveAspectRatio="xMidYMid slice" /></svg>
        </div>
        <div role=menu aria-label="Profile picture options for viewing and editing your photo" style="display:none">
          <div role=menuitem tabindex=0>Choose profile picture</div>
          <a role=menuitem href="/photo/?fbid=7319&set=a.4421">See profile picture</a>
        </div>
        <script>
        const options=OPTIONS;
        const old=OLD;
        const actions=document.querySelector('[role=button]');
        const photo=document.querySelector('svg image');
        photo.setAttribute('href',options.unclearThumbnail?old:(localStorage.getItem('savedPhoto') || old));
        function count(name) {const n=+(localStorage.getItem(name)||0)+1;localStorage.setItem(name,n);return n;}
        actions.onclick=()=>{const opened=actions.getAttribute('aria-expanded')==='true';
          actions.setAttribute('aria-expanded',opened?'false':'true');
          document.querySelector('[role=menu]').style.display=opened?'none':'block';};
        document.querySelector('[role=menuitem]').onclick=()=>{
          document.querySelector('[role=menu]').style.display='none';
          actions.setAttribute('aria-expanded','false');
          const dialog=document.createElement('div');dialog.setAttribute('role','dialog');
          dialog.setAttribute('aria-label','Choose profile picture');dialog.setAttribute('aria-modal','true');
          document.body.appendChild(dialog);
          function cancel() {count('cancels');dialog.remove();}
          function cancelButton() {if (!options.noCancel) {
            const b=document.createElement('div');b.setAttribute('role','button');b.setAttribute('tabindex','0');
            b.setAttribute('aria-label','Cancel');b.textContent='Cancel';b.onclick=cancel;dialog.appendChild(b);}}
          dialog.innerHTML='<div><input type=file accept="image/*" style="display:none"><div role=button aria-label="Upload photo" tabindex=0>Upload photo</div></div>';
          dialog.querySelector('input').onchange=e=>{
            const number=count('uploads');const file=e.target.files[0];
            const names=JSON.parse(localStorage.getItem('filenames')||'[]');names.push(file.name);localStorage.setItem('filenames',JSON.stringify(names));
            const reader=new FileReader();reader.onload=()=>{
              window.currentUpload=reader.result;
              if (number <= (options.uploadFailures||0)) {
                dialog.innerHTML='<div role=alert>Upload failed</div>';cancelButton();return;}
              dialog.innerHTML='<div role=slider aria-label="Move crop area"><div style="width:300px;height:300px;overflow:hidden;border-radius:50%"><img style="width:300px;height:300px;display:block"></div></div>';
              dialog.querySelector('img').src=options.brokenPreview?'data:image/png;base64,broken':reader.result;
              const slider=dialog.querySelector('[role=slider]');
              if (options.cropTooltip) {
                slider.style.position='relative';
                const tip=document.createElement('div');tip.id='crop-tip';
                tip.style='position:absolute;top:110px;left:0;width:300px;background:black;color:white;z-index:10';
                tip.innerHTML='<span>Drag or use arrow keys to reposition image</span>';slider.appendChild(tip);
              }
              if (options.duplicateCrop) slider.appendChild(slider.firstElementChild.cloneNode(true));
              if (options.rectangularCrop) slider.firstElementChild.style.height='220px';
              cancelButton();const save=document.createElement('div');save.setAttribute('role','button');
              save.setAttribute('aria-label','Save');save.setAttribute('tabindex','0');save.textContent='Save';
              save.setAttribute('aria-disabled', options.disabledSave?'true':'false');dialog.appendChild(save);
              save.onclick=()=>{
                const number=count('saves');
                if (number <= (options.saveFailures||0)) {
                  const error=document.createElement('div');error.setAttribute('role','alert');error.textContent='Save failed';dialog.appendChild(error);return;}
                if (options.pending) {save.setAttribute('aria-disabled','true');return;}
                const source=options.wrongImage?old:reader.result;
                if (!options.noPersistence) localStorage.setItem('savedPhoto',source);
                photo.setAttribute('href',options.unclearThumbnail?old:source);dialog.remove();
              };
            };reader.readAsDataURL(file);
          };
        };
        </script></body>'''.replace('OPTIONS', json.dumps(self.options)).replace('OLD', json.dumps(old))

    def start(self):
        self.page.goto('https://www.facebook.com/example.surname')

    def run_flow(self, timeout_ms=800):
        return upload.upload_and_save_profile_picture(self.page, self.reservation, self.store, timeout_ms=timeout_ms)

    def counts(self):
        return self.page.evaluate("['uploads','saves','cancels'].map(k=>+(localStorage.getItem(k)||0))")

    def test_save_once_and_verify_real_avatar_after_reload(self):
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')
        self.assertEqual(self.store.reserve('example-env'), self.reservation)
        self.assertEqual(self.store.reserve('second-env').filename, '2.png')
        self.assertFalse(self.page.is_closed())

    def test_fresh_and_saved_avatar_hold_top_through_verification_without_resave(self):
        self.start()
        def verify_then_restore_position(page, *args, **kwargs):
            verify_saved_avatar(page, *args, **kwargs)
            page.evaluate("document.body.style.minHeight='3000px';window.scrollTo(0,800)")
        with patch('account_creation.avatar_save.verify_saved_avatar', side_effect=verify_then_restore_position), patch.object(upload, 'verify_saved_avatar', side_effect=verify_then_restore_position):
            for _ in range(2):
                self.assertEqual(self.run_flow(), 'saved')
                self.assertEqual(self.page.evaluate('window.scrollY'), 0)
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_avatar_stays_top_during_upload_save_capture_and_reload(self):
        self.start()
        self.page.evaluate("document.body.style.minHeight='3000px';window.scrollTo(0,800)")
        steps = []
        real_upload, real_click, real_capture = Locator.set_input_files, Locator.click, Locator.screenshot
        real_reload = self.page.reload
        def drift_and_check(stage):
            self.page.evaluate("document.body.style.minHeight='3000px';window.scrollTo(0,800)")
            self.page.wait_for_timeout(60)
            self.assertEqual(self.page.evaluate('scrollY'), 0, stage)
            steps.append(stage)
        def upload_file(locator, *args, **kwargs):
            drift_and_check('upload')
            return real_upload(locator, *args, **kwargs)
        def click(locator, *args, **kwargs):
            if locator.get_attribute('aria-label') == 'Save':
                drift_and_check('save')
            return real_click(locator, *args, **kwargs)
        def capture(locator, *args, **kwargs):
            drift_and_check('capture')
            return real_capture(locator, *args, **kwargs)
        def reload(*args, **kwargs):
            result = real_reload(*args, **kwargs)
            drift_and_check('reload')
            return result
        with patch.object(Locator, 'set_input_files', upload_file), patch.object(Locator, 'click', click), \
                patch.object(Locator, 'screenshot', capture), patch.object(self.page, 'reload', reload):
            self.assertEqual(self.run_flow(), 'saved')
        self.assertTrue({'upload', 'save', 'capture', 'reload'} <= set(steps))
        self.assertEqual(self.counts(), [1, 1, 0])
        self.page.evaluate('window.scrollTo(0,800)')
        self.page.wait_for_timeout(60)
        self.assertEqual(self.page.evaluate('scrollY'), 800)

    def test_crop_tooltip_sibling_is_excluded_from_viewport_and_screenshot(self):
        self.options = {'cropTooltip': True}
        self.start()
        upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=800)
        signature = preview_signature(self.page, 800)
        self.assertTrue(visual.signatures_match(signature, visual.image_signature(png(drawing()))))
        self.assertTrue(self.page.locator('#crop-tip').is_visible())
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_ambiguous_or_rectangular_crop_does_not_save(self):
        for option in ('duplicateCrop', 'rectangularCrop'):
            with self.subTest(option=option):
                self.options = {option: True}
                self.start()
                with self.assertRaises(files.AvatarReviewRequired):
                    self.run_flow()
                self.assertEqual(self.counts()[1:], [0, 0])
                self.assertEqual(self.store.state(self.reservation)['status'], 'preview_ready')
                # 模拟用户关闭未保存预览，下一子场景仍使用同一临时图片分配。
                self.page.get_by_role('button', name='Cancel', exact=True).click()
                self.page.evaluate('localStorage.clear()')

    def test_resume_existing_preview_uses_original_picture_without_reupload(self):
        self.start()
        upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=800)
        self.store = files.AvatarStore(self.images, self.store.database)
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 1)

    def test_resume_wrong_preview_stops_without_save_cancel_or_reupload(self):
        self.start()
        upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=800)
        wrong = 'data:image/png;base64,' + base64.b64encode(png(drawing('purple'))).decode()
        self.page.locator('[role=slider] img').evaluate('(e, src) => e.src=src', wrong)
        with self.assertRaisesRegex(files.AvatarReviewRequired, '分配图片无法核对'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'preview_ready')

    def test_last_allowed_upload_preview_can_still_be_saved_on_resume(self):
        for _ in range(2):
            self.store.checkpoint(self.reservation, 'uploading')
            self.store.checkpoint(self.reservation, 'cancelled')
        self.start()
        upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=800)
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 3)

    def test_unclear_thumbnail_uses_full_photo_without_resaving_and_records_success(self):
        self.options = {'unclearThumbnail': True}
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')
        self.assertTrue(self.page.url.endswith('/example.surname'))
        self.assertEqual(self.page.evaluate("+(localStorage.getItem('viewedPhotos')||0)"), 1)

    def test_two_failed_uploads_cancel_then_retry_same_picture(self):
        self.options = {'uploadFailures': 2}
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [3, 1, 2])
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('filenames'))"), ['1.png'] * 3)

    def test_explicit_save_failure_cancels_then_retries(self):
        self.options = {'saveFailures': 1}
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [2, 2, 1])

    def test_late_ready_preview_is_verified_and_saved_without_cancel_or_reupload(self):
        self.start()
        original = upload.upload_profile_picture
        def late_ready(*args, **kwargs):
            original(*args, **kwargs)
            raise files.AvatarReviewRequired('synthetic timeout after preview becomes ready')
        with patch.object(upload, 'upload_profile_picture', side_effect=late_ready):
            self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 1)

    def test_last_inflight_upload_is_recovered_without_resetting_budget_or_reuploading(self):
        self.start()
        for _ in range(2):
            self.store.checkpoint(self.reservation, 'uploading')
            self.store.checkpoint(self.reservation, 'cancelled')
        checkpoint = self.store.checkpoint
        def interrupt_preview_record(reservation, status, **kwargs):
            if status == 'preview_ready':
                raise files.AvatarReviewRequired('synthetic lost preview checkpoint')
            return checkpoint(reservation, status, **kwargs)
        with patch.object(self.store, 'checkpoint', side_effect=interrupt_preview_record):
            with self.assertRaises(files.AvatarReviewRequired):
                upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=800)
        self.assertEqual(self.store.state(self.reservation)['status'], 'uploading')
        self.assertEqual(self.store.state(self.reservation)['attempts'], 3)
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 3)

    def test_explicit_save_failures_stop_after_two_retries(self):
        self.options = {'saveFailures': 10}
        self.start()
        with self.assertRaises(files.AvatarError):
            self.run_flow()
        self.assertEqual(self.counts(), [3, 3, 3])
        self.assertEqual(self.store.state(self.reservation)['status'], 'cancelled')

    def test_save_click_timeout_after_delivery_only_verifies_once(self):
        self.start()
        click = Locator.click
        def delivered_then_timeout(locator, *args, **kwargs):
            is_save = locator.get_attribute('aria-label') == 'Save'
            result = click(locator, *args, **kwargs)
            if is_save:
                raise PlaywrightTimeout('synthetic delivery timeout')
            return result
        with patch.object(Locator, 'click', delivered_then_timeout):
            self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_failed_uploads_stop_after_three_attempts_even_after_restart(self):
        self.options = {'uploadFailures': 10}
        self.start()
        with self.assertRaises(files.AvatarError):
            self.run_flow()
        self.assertEqual(self.counts(), [3, 0, 3])
        self.store = files.AvatarStore(self.images, self.store.database)
        with self.assertRaises(files.AvatarError):
            self.run_flow()
        self.assertEqual(self.counts(), [3, 0, 3])

    def test_missing_cancel_stops_without_repeated_upload(self):
        self.options = {'uploadFailures': 1, 'noCancel': True}
        self.start()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_broken_preview_or_disabled_save_is_never_saved(self):
        self.options = {'brokenPreview': True}
        self.start()
        with self.assertRaises(files.AvatarError):
            self.run_flow()
        self.assertEqual(self.counts(), [3, 0, 3])

    def test_disabled_save_is_never_clicked(self):
        self.options = {'disabledSave': True}
        self.start()
        with self.assertRaises(files.AvatarError):
            self.run_flow()
        self.assertEqual(self.counts(), [3, 0, 3])

    def test_ambiguous_save_does_not_cancel_resend_or_resave_after_restart(self):
        self.options = {'pending': True}
        self.start()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saving')
        self.store = files.AvatarStore(self.images, self.store.database)
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_late_save_completion_is_verified_without_another_save(self):
        self.options = {'pending': True}
        self.start()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.page.evaluate("localStorage.setItem('savedPhoto',window.currentUpload);document.querySelector('[role=dialog]').remove()")
        self.page.reload()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_wrong_avatar_or_unpersisted_change_is_not_success(self):
        self.options = {'noPersistence': True}
        self.start()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saving')

    def test_changed_url_with_old_avatar_is_not_success(self):
        self.options = {'wrongImage': True}
        self.start()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_saved_avatar_rerun_only_verifies_without_upload_or_save(self):
        self.start()
        self.run_flow()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_saving_checkpoint_failure_prevents_save_click(self):
        self.start()
        checkpoint = self.store.checkpoint
        def fail(reservation, status, **kwargs):
            if status == 'saving':
                raise files.AvatarError('无法保存检查点')
            return checkpoint(reservation, status, **kwargs)
        with patch.object(self.store, 'checkpoint', side_effect=fail):
            with self.assertRaises(files.AvatarError):
                self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_saved_checkpoint_failure_requires_review_without_repeat(self):
        self.start()
        checkpoint = self.store.checkpoint
        def fail(reservation, status, **kwargs):
            if status == 'saved':
                raise files.AvatarError('无法保存检查点')
            return checkpoint(reservation, status, **kwargs)
        with patch.object(self.store, 'checkpoint', side_effect=fail):
            with self.assertRaises(files.AvatarReviewRequired):
                self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_corrupt_saved_signature_stops_without_ui_actions(self):
        self.start()
        with closing(sqlite3.connect(self.store.database)) as connection:
            connection.execute("UPDATE assignments SET status='saving',attempts=1,expected_signature='invalid'")
            connection.commit()
        with self.assertRaises(files.AvatarReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [0, 0, 0])


class AvatarStateMigrationTests(unittest.TestCase):
    def test_saving_guard_blocks_unconfirmed_cancel_and_duplicate_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            drawing().save(root / '1.png')
            store = files.AvatarStore(root, root / 'state.sqlite3')
            reservation = store.reserve('example')
            store.checkpoint(reservation, 'uploading')
            store.checkpoint(reservation, 'preview_ready')
            store.remember_preview(reservation, visual.image_signature(png(drawing())))
            store.checkpoint(reservation, 'saving')
            for status in ('saving', 'uploading', 'cancelled'):
                with self.subTest(status=status), self.assertRaises(files.AvatarReviewRequired):
                    store.checkpoint(reservation, status)
            store.checkpoint(reservation, 'cancelled', confirmed_failure=True)
            store.checkpoint(reservation, 'uploading')
            self.assertIsNone(store.state(reservation)['expected_signature'])

    def test_v1_migrates_without_losing_allocation_or_consuming_next_picture(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            drawing().save(root / '1.png')
            database = root / 'old.sqlite3'
            store = files.AvatarStore(root, database)
            environment = 'example'
            import hashlib
            environment_key = hashlib.sha256(environment.encode()).hexdigest()
            digest = hashlib.sha256((root / '1.png').read_bytes()).hexdigest()
            with closing(sqlite3.connect(database)) as connection:
                connection.execute('CREATE TABLE assignments (environment TEXT PRIMARY KEY, pool TEXT NOT NULL, filename TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, UNIQUE(pool,filename))')
                connection.execute('INSERT INTO assignments VALUES (?,?,?,?,?)', (environment_key, store.pool, '1.png', digest, 'preview_ready'))
                connection.execute('PRAGMA user_version=1')
                connection.commit()
            reservation = store.reserve(environment)
            self.assertEqual(reservation.filename, '1.png')
            self.assertEqual(store.state(reservation)['attempts'], 0)
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 3)


if __name__ == '__main__':
    unittest.main()
