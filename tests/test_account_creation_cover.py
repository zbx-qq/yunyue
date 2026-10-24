import base64
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw
from playwright.sync_api import Error as PlaywrightError, Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import avatar_files, cover_files as files, cover_upload as cover, profiles, webmail
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic
from shared.environment_lock import EnvironmentInUse


def image(path, color='blue'):
    picture = Image.new('RGB', (600, 200), color)
    drawing = ImageDraw.Draw(picture)
    drawing.ellipse((200, 30, 350, 160), fill='gold')
    drawing.rectangle((350, 90, 470, 130), fill='green')
    picture.save(path)


class CoverFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.images = self.root / 'background'
        self.images.mkdir()
        self.database = self.root / 'covers.sqlite3'
        self.store = files.CoverStore(self.images, self.database)

    def test_numeric_order_same_environment_and_wrap(self):
        for number in (10, 1, 2):
            image(self.images / f'{number}.png')
        self.assertEqual(self.store.check_available(), '1.png')
        self.assertEqual(self.store.reserve('first').filename, '1.png')
        self.assertEqual(self.store.reserve('second').filename, '2.png')
        self.assertEqual(files.CoverStore(self.images, self.database).reserve('first').filename, '1.png')
        self.assertEqual(self.store.reserve('third').filename, '10.png')
        self.assertEqual(self.store.check_available(), '1.png')
        self.assertEqual(self.store.reserve('fourth').filename, '1.png')
        self.assertEqual(self.store.reserve('fifth').filename, '2.png')
        self.assertEqual(self.store.reserve('first').filename, '1.png')

    def test_empty_directory_error_uses_cover_wording(self):
        with self.assertRaises(files.CoverError) as caught:
            self.store.check_available()
        self.assertIn('背景图', str(caught.exception))
        self.assertNotIn('头像', str(caught.exception))

    def test_cover_allocation_does_not_consume_avatar_allocation(self):
        image(self.images / '1.png')
        image(self.images / '2.png')
        avatar = avatar_files.AvatarStore(self.images, self.root / 'avatars.sqlite3')
        self.assertEqual(avatar.reserve('example').filename, '1.png')
        self.assertEqual(self.store.reserve('example').filename, '1.png')
        self.assertEqual(self.store.reserve('second').filename, '2.png')
        self.assertEqual(avatar.reserve('example').filename, '1.png')

    def test_independent_pools_with_different_lengths_wrap_separately(self):
        image(self.images / '1.png')
        image(self.images / '2.png')
        avatar_dir = self.root / 'avatars'
        avatar_dir.mkdir()
        image(avatar_dir / '5.png')
        avatar = avatar_files.AvatarStore(avatar_dir, self.root / 'avatars.sqlite3')
        self.assertEqual([avatar.reserve(f'env-{i}').filename for i in range(5)], ['5.png'] * 5)
        self.assertEqual([self.store.reserve(f'env-{i}').filename for i in range(5)],
                         ['1.png', '2.png', '1.png', '2.png', '1.png'])
        self.assertEqual(files.CoverStore(self.images, self.database).check_available(), '2.png')

    def test_changed_file_or_directory_does_not_switch_to_next_picture(self):
        image(self.images / '1.png')
        self.store.reserve('example')
        image(self.images / '1.png', 'red')
        with self.assertRaises(files.CoverError):
            self.store.reserve('example')

    def test_concurrent_background_allocations_are_unique(self):
        for number in range(1, 5):
            image(self.images / f'{number}.png')
        def reserve(number):
            return files.CoverStore(self.images, self.database).reserve(f'env-{number}').filename
        with ThreadPoolExecutor(max_workers=4) as executor:
            self.assertEqual(set(executor.map(reserve, range(4))), {'1.png', '2.png', '3.png', '4.png'})

    def test_corrupt_database_is_not_reset(self):
        self.database.write_bytes(b'not a database')
        with self.assertRaises(files.CoverError):
            self.store.reserve('example')
        self.assertEqual(self.database.read_bytes(), b'not a database')


class CoverPageTests(unittest.TestCase):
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
        self.images = self.root / 'background'
        self.images.mkdir()
        image(self.images / '1.png')
        image(self.images / '2.png')
        self.store = files.CoverStore(self.images, self.root / 'covers.sqlite3')
        self.reservation = self.store.reserve('example-env')
        self.options = {}
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=self.fixture()))
        self.page = self.context.new_page()
        self.original = 'https://www.facebook.com/example.surname'

    def test_missing_cover_entry_appears_after_top_retry_before_first_click(self):
        self.page.goto(self.original)
        self.page.evaluate('''() => {
            const add=document.querySelector('[aria-label="Add cover photo"]');add.hidden=true;
            window.topRetries=0;const original=window.scrollTo.bind(window), click=add.onclick;
            window.scrollTo=(...args)=>{topRetries++;original(...args);add.hidden=false;};
            add.onclick=()=>{localStorage.setItem('resetsBeforeAdd',topRetries);click();};
        }''')
        self.assertEqual(cover.upload_and_save_cover(self.page, self.reservation, self.store, timeout_ms=1000), 'saved')
        self.assertEqual(self.page.evaluate("localStorage.getItem('resetsBeforeAdd')"), '1')
        self.assertEqual(self.page.evaluate("localStorage.getItem('uploads')"), '1')

    def test_still_missing_cover_entry_preserves_reservation_without_upload_or_save(self):
        self.page.goto(self.original)
        self.page.locator('[aria-label="Add cover photo"]').evaluate('e=>e.hidden=true')
        self.page.evaluate('() => {window.topRetries=0;window.scrollTo=()=>topRetries++;}')
        before = self.store.state(self.reservation)
        with self.assertRaises(files.CoverReviewRequired):
            cover.upload_and_save_cover(self.page, self.reservation, self.store, timeout_ms=300)
        self.assertEqual(self.page.evaluate('topRetries'), 1)
        self.assertEqual(self.store.state(self.reservation), before)
        self.assertIsNone(self.page.evaluate("localStorage.getItem('uploads')"))

    def fixture(self):
        buffer = io.BytesIO()
        Image.new('RGB', (600, 200), 'red').save(buffer, format='PNG')
        old = 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode()
        return '''<!doctype html><body><main role=main>
        <div id=banner></div><h1>Example Surname</h1>
        <div role=button aria-label="Add cover photo" aria-haspopup=dialog aria-expanded=false tabindex=0>Add cover photo</div>
        <input type=file accept="image/*" id=file style="display:none">
        </main><div role=menu style="display:none"><div role=menuitem tabindex=0>Upload photo</div></div>
        <script>
        const options=OPTIONS;const old=OLD;
        function count(key){localStorage.setItem(key,+(localStorage.getItem(key)||0)+1);}
        const add=document.querySelector('[aria-label="Add cover photo"]');
        const banner=document.querySelector('#banner');const file=document.querySelector('#file');
        function show(source,editing=false){
            if(options.layered){
                const height=options.layerHeight||200;
                banner.innerHTML='<div id="cover-frame" style="position:relative;width:600px;height:200px;overflow:hidden">'+
                  '<img id="backdrop" width="600" height="200" style="position:absolute;left:0;top:0">'+
                  '<div '+(editing?'role="application" tabindex="0"':'')+' style="position:absolute;width:600px;height:200px;overflow:hidden">'+
                  '<img data-imgperflogname="profileCoverPhoto" style="display:block;position:relative;width:600px;height:'+height+'px;top:'+((200-height)/2)+'px">'+
                  '</div>'+(editing?'<div id="drag-tip" style="position:absolute;left:100px;top:75px;background:black;color:white;z-index:5"><span>Drag or use arrow keys to reposition image</span></div>':'')+'</div>';
                banner.querySelector('#backdrop').src=source+'#decorative';
                banner.querySelector('[data-imgperflogname]').src=source;
                if(options.multipleMarked){const second=banner.querySelector('[data-imgperflogname]').cloneNode(true);banner.querySelector('#cover-frame').append(second);}
            }else{banner.innerHTML='<img width=600 height=200 style="display:block;object-fit:cover">';banner.querySelector('img').src=source;}
        }
        const saved=localStorage.getItem('cover');if(saved)show(saved);
        if(options.stalePreview)show(old);
        if(options.wrongAccept)file.accept='video/*';
        if(options.expanded){add.setAttribute('aria-expanded','true');document.querySelector('[role=menu]').style.display='block';}
        add.onclick=()=>{count('addClicks');const open=add.getAttribute('aria-expanded')==='true';
            add.setAttribute('aria-expanded',open?'false':'true');document.querySelector('[role=menu]').style.display=open?'none':'block';};
        document.querySelector('[role=menuitem]').onclick=()=>{count('menuClicks');file.click();};
        file.onchange=e=>{
            count('uploads');localStorage.setItem('filename',e.target.files[0].name);
            const reader=new FileReader();reader.onload=()=>{
                window.chosen=reader.result;if(!options.stalePreview)show(options.brokenPreview?'data:image/png;base64,broken':reader.result,true);
                if(options.duplicate){const second=document.createElement('img');second.src=old;second.width=600;second.height=200;banner.appendChild(second);}
                const bar=document.createElement('div');bar.id='editing';
                bar.innerHTML='<div role=button aria-label="Save changes" tabindex=0>Save changes</div><div aria-hidden=true><div role=button aria-hidden=true aria-disabled=true aria-label=Cancel tabindex=-1>Cancel</div></div>';
                document.body.appendChild(bar);
                const save=bar.querySelector('[aria-label="Save changes"]');save.setAttribute('aria-disabled',options.disabledSave?'true':'false');
                if(options.hiddenSave){const prototype=save.cloneNode(true);prototype.setAttribute('aria-hidden','true');prototype.setAttribute('aria-disabled','true');bar.appendChild(prototype);}
                bar.querySelector('[aria-label=Cancel]').onclick=()=>count('cancelClicks');
                save.onclick=()=>{count('saves');if(options.pending){save.setAttribute('aria-disabled','true');return;}
                    const source=options.wrongImage?old:reader.result;
                    if(!options.noPersistence)localStorage.setItem('cover',source);show(source);bar.remove();};
            };reader.readAsDataURL(e.target.files[0]);
        };
        </script></body>'''.replace('OPTIONS', json.dumps(self.options)).replace('OLD', json.dumps(old))

    def start(self):
        self.page.goto(self.original)

    def run_flow(self):
        return cover.upload_and_save_cover(self.page, self.reservation, self.store, timeout_ms=500)

    def counts(self):
        return self.page.evaluate("['uploads','saves','cancelClicks'].map(k=>+(localStorage.getItem(k)||0))")

    def test_upload_save_changes_and_refresh_success_without_cancel(self):
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.page.evaluate("localStorage.getItem('filename')"), '1.png')
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')
        self.assertFalse(self.page.is_closed())

    def test_cover_stays_top_during_upload_save_capture_refresh_and_saved_resume(self):
        self.start()
        self.page.evaluate("document.body.style.minHeight='3000px';window.scrollTo(0,800)")
        steps = []
        real_click, real_capture, real_reload = Locator.click, self.page.screenshot, self.page.reload
        def drift_and_check(stage):
            self.page.evaluate("document.body.style.minHeight='3000px';window.scrollTo(0,800)")
            self.page.wait_for_timeout(60)
            self.assertEqual(self.page.evaluate('scrollY'), 0, stage)
            steps.append(stage)
        def click(locator, *args, **kwargs):
            name = locator.get_attribute('aria-label') or locator.inner_text()
            if name in {'Add cover photo', 'Upload photo', 'Save changes'}:
                drift_and_check(name)
            return real_click(locator, *args, **kwargs)
        def capture(*args, **kwargs):
            drift_and_check('capture')
            return real_capture(*args, **kwargs)
        def reload(*args, **kwargs):
            result = real_reload(*args, **kwargs)
            drift_and_check('reload')
            return result
        with patch.object(Locator, 'click', click), patch.object(self.page, 'screenshot', capture), \
                patch.object(self.page, 'reload', reload):
            self.assertEqual(self.run_flow(), 'saved')
            self.assertEqual(self.run_flow(), 'saved')
        self.assertTrue({'Add cover photo', 'Upload photo', 'Save changes', 'capture', 'reload'} <= set(steps))
        self.assertEqual(steps.count('Save changes'), 1)
        self.assertEqual(steps.count('reload'), 2)
        self.assertEqual(self.counts(), [1, 1, 0])
        self.page.evaluate('window.scrollTo(0,800)')
        self.page.wait_for_timeout(60)
        self.assertEqual(self.page.evaluate('scrollY'), 800)

    def test_unconfirmed_top_has_fixed_diagnostic_and_does_not_upload(self):
        self.start()
        self.page.evaluate('''() => {document.body.style.minHeight='3000px';window.scrollTo(0,800);
            window.scrollTo=()=>{};document.scrollingElement.scrollTo=()=>{};}''')
        before = self.store.state(self.reservation)
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual(caught.exception.diagnostic, ApiDiagnostic('cover_scroll', 'cover_scroll_failed'))
        self.assertEqual(self.store.state(self.reservation), before)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_expanded_add_menu_is_not_toggled(self):
        self.options = {'expanded': True}
        self.start()
        self.run_flow()
        self.assertEqual(self.page.evaluate("+(localStorage.getItem('addClicks')||0)"), 0)

    def test_stale_preview_or_broken_image_is_not_saved(self):
        self.options = {'stalePreview': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_broken_preview_is_not_saved(self):
        self.options = {'brokenPreview': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason),
                         ('cover_preview', 'cover_image_loading'))
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_disabled_save_does_not_click_cancel_or_save(self):
        self.options = {'disabledSave': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual(caught.exception.diagnostic.reason, 'cover_save_not_ready')
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_multiple_banner_candidates_are_not_guessed(self):
        self.options = {'duplicate': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual(caught.exception.diagnostic.reason, 'cover_image_ambiguous')
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_marked_cover_ignores_decorative_duplicate_and_hidden_save(self):
        self.options = {'layered': True, 'hiddenSave': True}
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')

    def test_marked_cover_ignores_an_unrelated_large_feed_picture(self):
        self.options = {'layered': True}
        self.start()
        buffer = io.BytesIO()
        Image.new('RGB', (600, 200), 'red').save(buffer, format='PNG')
        self.page.locator('main').evaluate('''(e,src)=>{
            const picture=document.createElement('img');picture.src=src;picture.width=600;picture.height=200;
            e.appendChild(picture);
        }''', 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode())
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_marked_clipped_cover_uses_visible_viewport_without_drag_text(self):
        tall = self.root / 'tall'
        tall.mkdir()
        picture = Image.new('RGB', (600, 400), 'blue')
        drawing = ImageDraw.Draw(picture)
        drawing.rectangle((0, 0, 599, 95), fill='red')
        drawing.rectangle((0, 305, 599, 399), fill='purple')
        drawing.ellipse((200, 130, 350, 260), fill='gold')
        picture.save(tall / '1.png')
        self.store = files.CoverStore(tall, self.root / 'tall.sqlite3')
        self.reservation = self.store.reserve('example-env')
        self.options = {'layered': True, 'layerHeight': 400}
        self.start()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_multiple_marked_cover_nodes_remain_ambiguous(self):
        self.options = {'layered': True, 'multipleMarked': True}
        self.start()
        with self.assertRaisesRegex(files.CoverReviewRequired, '多个明确封面图节点'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def stop_after_file_selection(self):
        self.options = {'layered': True}
        self.start()
        with patch.object(cover, '_cover_candidate', side_effect=files.CoverReviewRequired('old candidate ambiguity')):
            with self.assertRaises(files.CoverReviewRequired):
                self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'uploading')

    def test_uploading_preview_resumes_without_another_file_selection(self):
        self.stop_after_file_selection()
        self.store = files.CoverStore(self.images, self.store.database)
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 1)

    def test_cover_capture_restores_drag_tip_after_excluding_it(self):
        self.stop_after_file_selection()
        expected = cover._wait_cover(self.page, self.original, 500)
        self.assertIsNotNone(expected)
        self.assertTrue(cover._matches_source(self.page, expected, self.store.payload(self.reservation)))
        self.assertTrue(self.page.locator('#drag-tip').is_visible())
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_broken_marked_cover_does_not_fall_back_to_loaded_backdrop(self):
        self.stop_after_file_selection()
        self.page.locator('[data-imgperflogname]').evaluate("e=>e.src='data:image/png;base64,broken'")
        with self.assertRaisesRegex(files.CoverReviewRequired, '预览未能确认'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_ready_preview_after_checkpoint_failure_can_resume_once(self):
        self.start()
        original = self.store.checkpoint
        def fail(reservation, status):
            if status == 'saving':
                raise files.CoverError('fake saving checkpoint failure')
            return original(reservation, status)
        with patch.object(self.store, 'checkpoint', side_effect=fail), self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.store.state(self.reservation)['status'], 'preview_ready')
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_wrong_existing_preview_is_not_saved_or_reuploaded(self):
        self.stop_after_file_selection()
        buffer = io.BytesIO()
        Image.new('RGB', (600, 200), 'red').save(buffer, format='PNG')
        self.page.locator('[data-imgperflogname]').evaluate('(e,source)=>e.src=source',
            'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode())
        with self.assertRaisesRegex(files.CoverReviewRequired, '分配图片无法核对'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_missing_paused_preview_does_not_upload_again(self):
        self.stop_after_file_selection()
        self.page.locator('#editing').evaluate('e=>e.remove()')
        with self.assertRaisesRegex(files.CoverReviewRequired, '原背景图预览'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_lost_unsaved_preview_and_confirmed_blank_cover_reupload_same_file(self):
        self.stop_after_file_selection()
        self.page.reload()
        self.store = files.CoverStore(self.images, self.store.database)
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [2, 1, 0])
        self.assertEqual(self.page.evaluate("localStorage.getItem('filename')"), self.reservation.filename)
        self.assertEqual(self.store.reserve('example-env'), self.reservation)
        self.assertEqual(self.store.state(self.reservation)['attempts'], 2)

    def test_ready_but_never_saved_preview_can_reupload_after_page_reload(self):
        self.stop_after_file_selection()
        self.store.checkpoint(self.reservation, 'preview_ready')
        self.page.reload()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [2, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 2)

    def test_saving_record_with_blank_cover_never_reuploads_or_resaves(self):
        self.options = {'pending': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.page.reload()
        self.store = files.CoverStore(self.images, self.store.database)
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saving')

    def test_saved_record_with_missing_cover_only_verifies(self):
        self.start()
        self.run_flow()
        self.page.evaluate("localStorage.removeItem('cover')")
        self.page.reload()
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saved')

    def test_cover_appearing_after_refresh_stops_blank_cover_retry(self):
        self.stop_after_file_selection()
        self.page.reload()
        source = 'data:image/png;base64,' + base64.b64encode(self.store.payload(self.reservation)['buffer']).decode()
        self.page.evaluate("src=>localStorage.setItem('cover',src)", source)
        with self.assertRaisesRegex(files.CoverReviewRequired, '刷新后未能确认空白封面'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_loading_or_broken_marked_cover_is_not_a_blank_cover(self):
        self.stop_after_file_selection()
        self.page.reload()
        self.page.locator('main').evaluate('''e=>{
          const image=document.createElement('img');image.dataset.imgperflogname='profileCoverPhoto';
          image.src='data:image/png;base64,broken';e.appendChild(image);
        }''')
        with self.assertRaisesRegex(files.CoverReviewRequired, '不是可确认的空白封面'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_busy_blank_cover_is_not_reuploaded(self):
        self.stop_after_file_selection()
        self.page.reload()
        self.page.locator('main').evaluate("e=>e.setAttribute('aria-busy','true')")
        with self.assertRaisesRegex(files.CoverReviewRequired, '不是可确认的空白封面'):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_lost_preview_retry_respects_existing_three_upload_limit(self):
        for _ in range(2):
            self.store.checkpoint(self.reservation, 'uploading')
            self.store.checkpoint(self.reservation, 'cancelled')
        self.stop_after_file_selection()
        self.page.reload()
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])
        self.assertEqual(self.store.state(self.reservation)['attempts'], 3)

    def test_untracked_preview_is_not_replaced_or_saved(self):
        self.start()
        self.page.locator('body').evaluate('e=>e.insertAdjacentHTML("beforeend", \'<button>Save changes</button>\')')
        with self.assertRaisesRegex(files.CoverReviewRequired, '未关联上传记录'):
            self.run_flow()
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_wrong_file_chooser_accept_does_not_choose_file(self):
        self.options = {'wrongAccept': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired):
            self.run_flow()
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_save_delivery_timeout_verifies_without_repeat(self):
        self.start()
        click = Locator.click
        def delivered(locator, *args, **kwargs):
            is_save = locator.get_attribute('aria-label') == 'Save changes'
            result = click(locator, *args, **kwargs)
            if is_save:
                raise PlaywrightTimeout('synthetic timeout')
            return result
        with patch.object(Locator, 'click', delivered):
            self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_pending_save_blocks_reupload_and_resave_after_restart(self):
        self.options = {'pending': True}
        self.start()
        for _ in range(2):
            with self.assertRaises(files.CoverReviewRequired) as caught:
                self.run_flow()
            diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
            self.assertEqual((diagnostic.stage, diagnostic.reason), ('cover_save_wait', 'cover_save_visible'))
            self.store = files.CoverStore(self.images, self.store.database)
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_unpersisted_background_is_not_success(self):
        self.options = {'noPersistence': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason),
                         ('cover_verify', 'cover_image_missing'))
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saving')

    def test_wrong_background_after_save_is_not_success(self):
        self.options = {'wrongImage': True}
        self.start()
        with self.assertRaises(files.CoverReviewRequired) as caught:
            self.run_flow()
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason),
                         ('cover_verify', 'cover_signature_mismatch'))
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_post_refresh_snapshot_failures_have_distinct_safe_reasons(self):
        self.start()
        source = 'data:image/png;base64,' + base64.b64encode(self.store.payload(self.reservation)['buffer']).decode()
        expected = cover.cover_signature(self.store.payload(self.reservation)['buffer'])
        image = '<img data-imgperflogname="profileCoverPhoto" width="600" height="200" src="' + source + '">'
        cases = (
            ('<section></section>', 'cover_main_missing'),
            ('<main></main><main></main>', 'cover_main_ambiguous'),
            ('<main></main>', 'cover_image_missing'),
            ('<main>' + image.replace('<img', '<img style="display:none"') + '</main>', 'cover_image_hidden'),
            ('<main>' + image.replace(source, 'data:image/png;base64,broken') + '</main>', 'cover_image_loading'),
            ('<main>' + image.replace('width="600"', 'width="200"').replace('height="200"', 'height="70"') + '</main>', 'cover_image_geometry'),
            ('<main style="margin-top:2000px">' + image + '</main>', 'cover_image_viewport'),
            ('<main>' + image + image + '</main>', 'cover_image_ambiguous'),
        )
        for body, reason in cases:
            with self.subTest(reason=reason):
                self.page.set_content('<!doctype html><body>' + body + '</body>')
                self.page.wait_for_function('Array.from(document.images).every(i=>i.complete)')
                with patch.object(self.page, 'reload', return_value=MagicMock(status=200)), self.assertRaises(files.CoverReviewRequired) as caught:
                    cover.verify_saved_cover(self.page, expected, self.original, timeout_ms=100)
                diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
                # 歧义在刷新前就应停止，其他缺失/加载问题仍保留原刷新确认机会。
                self.assertEqual(diagnostic.stage, 'cover_before_refresh' if reason == 'cover_image_ambiguous' else 'cover_verify')
                self.assertEqual(diagnostic.reason, reason)

    def test_refresh_timeout_http_failure_and_editor_reappearing_are_distinct(self):
        self.start()
        self.run_flow()
        expected = self.store.state(self.reservation)['expected_signature']
        for failure in (PlaywrightTimeout('fake-private-control-url'), MagicMock(status=503)):
            with self.subTest(failure=type(failure).__name__):
                options = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                with patch.object(self.page, 'reload', **options), self.assertRaises(files.CoverReviewRequired) as caught:
                    cover.verify_saved_cover(self.page, expected, self.original, timeout_ms=100)
                diagnostic = caught.exception.diagnostic
                self.assertEqual(diagnostic.stage, 'cover_refresh')
                self.assertEqual(diagnostic.reason, 'cover_control_timeout' if isinstance(failure, Exception) else 'http_error')
                self.assertEqual(diagnostic.http_status, None if isinstance(failure, Exception) else 503)
                self.assertNotIn('fake-private', error_diagnostic(caught.exception))
        def editor_after_reload(**kwargs):
            self.page.locator('body').evaluate('e=>e.insertAdjacentHTML("beforeend","<button>Save changes</button>")')
            return MagicMock(status=200)
        with patch.object(self.page, 'reload', side_effect=editor_after_reload), self.assertRaises(files.CoverReviewRequired) as caught:
            cover.verify_saved_cover(self.page, expected, self.original, timeout_ms=100)
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason),
                         ('cover_refresh_wait', 'cover_save_visible'))
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_invalid_signature_and_capture_errors_do_not_repeat_upload_or_save(self):
        self.start()
        self.run_flow()
        expected = self.store.state(self.reservation)['expected_signature']
        with self.assertRaises(files.CoverReviewRequired) as caught:
            cover.verify_saved_cover(self.page, 'invalid-private-signature', self.original, timeout_ms=100)
        self.assertEqual(caught.exception.diagnostic.reason, 'cover_signature_invalid')
        with patch.object(cover, 'cover_signature', side_effect=ValueError('fake-private-image-data')), patch.object(self.page, 'reload', return_value=MagicMock(status=200)), self.assertRaises(files.CoverReviewRequired) as caught:
            cover.verify_saved_cover(self.page, expected, self.original, timeout_ms=100)
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason), ('cover_verify', 'cover_capture_invalid'))
        for error, reason in ((PlaywrightTimeout('fake-private-url'), 'cover_capture_timeout'),
                              (PlaywrightError('fake-private-url'), 'cover_capture_failed')):
            with patch.object(self.page, 'screenshot', side_effect=error), self.assertRaises(files.CoverReviewRequired) as caught:
                cover.verify_saved_cover(self.page, expected, self.original, timeout_ms=100)
            self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason), ('cover_before_refresh', reason))
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_saved_state_rerun_only_checks_without_uploading(self):
        self.start()
        self.run_flow()
        self.assertEqual(self.run_flow(), 'saved')
        self.assertEqual(self.counts(), [1, 1, 0])

    def test_saving_checkpoint_failure_prevents_save_changes(self):
        self.start()
        checkpoint = self.store.checkpoint
        def fail(reservation, status):
            if status == 'saving':
                raise files.CoverError('无法保存检查点')
            return checkpoint(reservation, status)
        with patch.object(self.store, 'checkpoint', side_effect=fail):
            with self.assertRaises(files.CoverReviewRequired):
                self.run_flow()
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_saved_checkpoint_failure_requires_review_without_resaving(self):
        self.start()
        checkpoint = self.store.checkpoint
        def fail(reservation, status):
            if status == 'saved':
                raise files.CoverError('无法保存检查点')
            return checkpoint(reservation, status)
        with patch.object(self.store, 'checkpoint', side_effect=fail):
            with self.assertRaises(files.CoverReviewRequired) as caught:
                self.run_flow()
        self.assertEqual((caught.exception.diagnostic.stage, caught.exception.diagnostic.reason),
                         ('cover_checkpoint', 'cover_checkpoint_write'))
        self.assertEqual(self.counts(), [1, 1, 0])
        self.assertEqual(self.store.state(self.reservation)['status'], 'saving')

    def test_external_page_is_not_operated(self):
        self.page.goto('https://other.example.test/')
        with self.assertRaises(files.CoverError):
            self.run_flow()
        self.assertEqual(self.counts(), [0, 0, 0])


class CoverAdapterTests(unittest.TestCase):
    def test_cover_cli_prints_fixed_phase_and_reason_for_review_and_file_failure(self):
        for failure, code in ((cover._failure('保存结果未确认', 'cover_verify', 'cover_signature_mismatch'), 6),
                              (files.CoverError('背景图文件无法读取'), 8)):
            if code == 8:
                failure.diagnostic = ApiDiagnostic('cover_file', 'cover_data_error')
            output = io.StringIO()
            with patch.object(cover, 'upload_cover_in_environment', side_effect=failure), patch('sys.stdout', output):
                self.assertEqual(cover.main(['--environment-id', 'example-env']), code)
            self.assertIn('阶段：', output.getvalue())
            self.assertIn('原因：', output.getvalue())

    def test_busy_environment_does_not_allocate_or_open(self):
        with patch.object(cover, 'environment_lock', side_effect=EnvironmentInUse('占用')), patch.object(
                cover, 'CoverStore') as store, patch.object(profiles.AdsPowerProfileClient, 'start_environment') as start:
            with self.assertRaises(files.CoverError):
                cover.upload_cover_in_environment('example-env', {'full_name': 'Example Surname'})
        store.assert_not_called()
        start.assert_not_called()

    def test_background_precheck_failure_does_not_create_environment(self):
        with patch.object(webmail, 'registration_identity'), patch.object(webmail, 'credentials_from_config'), patch.object(
                webmail, 'AvatarStore'), patch.object(webmail, 'CoverStore') as store, patch.object(
                profiles, 'create_profile_from_config') as create, patch('sys.stdout', io.StringIO()):
            store.return_value.check_available.side_effect = files.CoverError('背景图已用完')
            self.assertEqual(webmail.main(['--create-and-login', '--submit-profile']), 8)
        create.assert_not_called()

    def test_cover_only_opens_exact_environment_without_registering_or_uploading_avatar(self):
        client, playwright, browser, page, store = [MagicMock() for _ in range(5)]
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        playwright.chromium.connect_over_cdp.return_value = browser
        with patch.object(cover, 'ensure_facebook_notifications_ready', return_value='ready') as ready, patch.object(cover, 'allow_facebook_notifications') as allow, patch.object(cover, 'environment_lock'), patch.object(cover, 'CoverStore', return_value=store), patch.object(
                profiles, 'AdsPowerProfileClient', return_value=client), patch.object(cover, 'sync_playwright') as factory, patch.object(
                cover, 'bounded_browser_call', side_effect=lambda obj, method, timeout: getattr(obj, method)()), patch.object(
                cover, 'open_own_profile') as navigate, patch.object(cover, 'upload_and_save_cover', return_value='saved') as send:
            factory.return_value.__enter__.return_value = playwright
            self.assertEqual(cover.upload_cover_in_environment('example-env', {'full_name': 'Example Surname'}), 'saved')
        client.start_environment.assert_called_once_with('example-env')
        allow.assert_called_once_with(browser.contexts[0])
        ready.assert_called_once_with(page)
        client.create_profile.assert_not_called()
        store.reserve.assert_called_once_with('example-env')
        navigate.assert_called_once_with(page, 'Example Surname')
        send.assert_called_once_with(page, store.reserve.return_value, store)
        browser.close.assert_not_called()
        page.close.assert_not_called()

    def test_cli_passes_background_directory_and_reports_cover_result(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(webmail, 'login_webmail_in_environment', return_value=webmail.WebmailLoginResult(
                'example-env', 'logged_in', 'opened', 'submitted_needs_review', 'opened', 'saved', 'saved')) as run, patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile', '--background-directory', 'fake-background']), 0)
        self.assertEqual(run.call_args.kwargs['background_directory'], 'fake-background')
        self.assertIn('头像与背景图均已保存', output.getvalue())


if __name__ == '__main__':
    unittest.main()
