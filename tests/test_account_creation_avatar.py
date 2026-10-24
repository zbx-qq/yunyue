import io
import hashlib
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from playwright.sync_api import sync_playwright

from account_creation import avatar_files as files, avatar_upload as upload, profiles, webmail
from shared.environment_lock import EnvironmentInUse


def picture(path, color='blue'):
    Image.new('RGB', (32, 32), color).save(path)


class AvatarFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.images = self.root / 'images'
        self.images.mkdir()
        self.database = self.root / 'state' / 'avatars.sqlite3'
        self.store = files.AvatarStore(self.images, self.database)

    def test_numeric_order_persistence_and_same_environment_retry(self):
        for number in (10, 2, 1):
            picture(self.images / f'{number}.png')
        self.assertEqual(self.store.reserve('first-environment').filename, '1.png')
        self.assertEqual(files.AvatarStore(self.images, self.database).reserve('second').filename, '2.png')
        self.assertEqual(self.store.reserve('first-environment').filename, '1.png')
        self.assertEqual(self.store.reserve('third').filename, '10.png')
        self.assertEqual(self.store.reserve('fourth').filename, '1.png')
        self.assertEqual(self.store.reserve('fifth').filename, '2.png')
        self.assertEqual(self.store.reserve('first-environment').filename, '1.png')
        with closing(sqlite3.connect(self.database)) as connection:
            environments = [row[0] for row in connection.execute('SELECT environment FROM assignments')]
        self.assertNotIn('first-environment', environments)

    def test_precheck_does_not_consume_picture(self):
        picture(self.images / '1.png')
        self.assertEqual(self.store.check_available(), '1.png')
        self.assertEqual(self.store.check_available(), '1.png')
        self.assertEqual(self.store.reserve('example').filename, '1.png')

    def test_cluster_reservation_uses_exact_central_picture_and_preserves_retry(self):
        picture(self.images / '1.png')
        picture(self.images / '2.png', 'red')
        chosen = {'filename': '2.png', 'digest': hashlib.sha256((self.images / '2.png').read_bytes()).hexdigest()}
        allocator = MagicMock(return_value=chosen)
        with files.coordinated_images(allocator):
            first = self.store.reserve('cluster-environment')
            self.assertEqual(first.filename, '2.png')
            self.assertEqual(first, self.store.reserve('cluster-environment'))
        allocator.assert_called_with('avatar', 'cluster-environment')

    def test_cluster_reservation_does_not_fall_back_when_missing_or_mismatched(self):
        picture(self.images / '1.png')
        for chosen in ({'filename': '2.png', 'digest': 'a' * 64}, {'filename': '1.png', 'digest': 'a' * 64}):
            with self.subTest(chosen=chosen), files.coordinated_images(lambda *args: chosen):
                with self.assertRaises(files.AvatarError):
                    self.store.reserve('cluster-environment')

    def test_reserved_but_not_uploaded_picture_is_not_given_to_other_environment(self):
        picture(self.images / '1.png')
        picture(self.images / '2.png')
        first = self.store.reserve('first')
        self.store.checkpoint(first, 'uploading')
        self.assertEqual(self.store.reserve('second').filename, '2.png')
        self.assertEqual(self.store.reserve('first'), first)

    def test_added_pictures_follow_numeric_cursor_and_wrap(self):
        picture(self.images / '2.png')
        self.store.reserve('first')
        picture(self.images / '1.png')
        self.assertEqual(self.store.reserve('second').filename, '1.png')
        picture(self.images / '3.jpg')
        self.assertEqual(self.store.reserve('third').filename, '2.png')
        self.assertEqual(self.store.reserve('fourth').filename, '3.jpg')

    def test_missing_or_replaced_allocated_picture_does_not_switch(self):
        first_path = self.images / '1.png'
        picture(first_path)
        picture(self.images / '2.png')
        self.store.reserve('first')
        picture(first_path, 'red')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('first')
        first_path.unlink()
        with self.assertRaises(files.AvatarError):
            self.store.reserve('first')
        self.assertEqual(self.store.reserve('second').filename, '2.png')

    def test_bad_next_picture_stops_instead_of_skipping(self):
        (self.images / '1.png').write_bytes(b'not a picture')
        picture(self.images / '2.png')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')
        (self.images / '1.png').unlink()
        picture(self.images / '1.png')
        self.assertEqual(self.store.reserve('example').filename, '1.png')

    def test_missing_empty_or_only_unsupported_images_stop(self):
        for directory in (self.root / 'missing', self.images):
            with self.subTest(directory=directory), self.assertRaises(files.AvatarError):
                files.AvatarStore(directory, self.database).reserve('example')
        (self.images / 'notes.txt').write_text('not a picture')
        picture(self.images / 'portrait.png')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')

    def test_duplicate_number_in_different_extensions_or_leading_zeros_stops(self):
        picture(self.images / '1.png')
        picture(self.images / '01.jpg')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')

    def test_concurrent_reservations_are_unique_and_sequential(self):
        for number in range(1, 9):
            picture(self.images / f'{number}.png')
        def reserve(number):
            return files.AvatarStore(self.images, self.database).reserve(f'env-{number}').filename
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(reserve, range(8)))
        self.assertEqual(set(results), {f'{number}.png' for number in range(1, 9)})
        self.assertEqual(self.store.reserve('ninth').filename, '1.png')

    def test_changed_pool_for_same_environment_stops(self):
        picture(self.images / '1.png')
        self.store.reserve('example')
        other = self.root / 'other'
        other.mkdir()
        picture(other / '1.png')
        with self.assertRaises(files.AvatarError):
            files.AvatarStore(other, self.database).reserve('example')

    def test_corrupt_database_does_not_reset_sequence(self):
        self.database.parent.mkdir()
        self.database.write_bytes(b'not a sqlite database')
        picture(self.images / '1.png')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')
        self.assertEqual(self.database.read_bytes(), b'not a sqlite database')

    def test_payload_matches_record_and_post_read_file_change_does_not_change_buffer(self):
        path = self.images / '1.png'
        picture(path)
        original = path.read_bytes()
        reservation = self.store.reserve('example')
        payload = self.store.payload(reservation)
        picture(path, 'red')
        self.assertEqual(payload['buffer'], original)
        self.assertEqual((payload['name'], payload['mimeType']), ('1.png', 'image/png'))
        with self.assertRaises(files.AvatarError):
            self.store.payload(reservation)

    def test_wrong_extension_and_truncated_picture_are_rejected(self):
        path = self.images / '1.jpg'
        Image.new('RGB', (32, 32)).save(path, format='PNG')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')
        path.unlink()
        path = self.images / '1.png'
        picture(path)
        path.write_bytes(path.read_bytes()[:-12])
        with self.assertRaises(files.AvatarError):
            self.store.reserve('example')

    def test_preview_checkpoint_can_retry_same_picture_but_not_change_order(self):
        picture(self.images / '1.png')
        first = self.store.reserve('example')
        with self.assertRaises(files.AvatarError):
            self.store.checkpoint(first, 'preview_ready')
        self.store.checkpoint(first, 'uploading')
        self.store.checkpoint(first, 'preview_ready')
        self.assertEqual(self.store.reserve('example'), first)
        self.store.checkpoint(first, 'uploading')

    def test_corrupt_assignment_status_is_not_overwritten(self):
        picture(self.images / '1.png')
        reservation = self.store.reserve('example')
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("UPDATE assignments SET status='invalid'")
            connection.commit()
        with self.assertRaises(files.AvatarError):
            self.store.checkpoint(reservation, 'uploading')

    def test_multiple_cycles_restart_precheck_and_retry_do_not_advance_cursor(self):
        for number in (1, 4):
            picture(self.images / f'{number}.png')
        reservations = [self.store.reserve('first'), self.store.reserve('second')]
        restarted = files.AvatarStore(self.images, self.database)
        self.assertEqual(restarted.check_available(), '1.png')
        self.assertEqual(restarted.check_available(), '1.png')
        self.assertEqual(restarted.reserve('first'), reservations[0])
        self.assertEqual([restarted.reserve(f'next-{i}').filename for i in range(5)],
                         ['1.png', '4.png', '1.png', '4.png', '1.png'])
        self.assertEqual(restarted.reserve('second'), reservations[1])
        self.assertEqual(restarted.check_available(), '4.png')

    def test_single_picture_reuse_keeps_upload_state_and_budget_per_environment(self):
        picture(self.images / '1.png')
        first = self.store.reserve('first')
        self.store.checkpoint(first, 'uploading')
        self.store.checkpoint(first, 'preview_ready')
        from account_creation.avatar_verification import image_signature
        signature = image_signature(self.store.payload(first)['buffer'])
        self.store.remember_preview(first, signature)
        self.store.checkpoint(first, 'saving')
        self.store.checkpoint(first, 'saved')
        before = self.store.state(first)
        second = self.store.reserve('second')
        self.assertEqual(second.filename, first.filename)
        self.assertEqual(self.store.state(second), {'status': 'reserved', 'attempts': 0, 'expected_signature': None})
        self.store.checkpoint(second, 'uploading')
        self.assertEqual(self.store.state(first), before)
        self.assertEqual(self.store.reserve('first'), first)

    def test_concurrent_multiple_cycles_follow_one_atomic_cursor(self):
        for number in (1, 2, 10):
            picture(self.images / f'{number}.png')
        def reserve(number):
            return files.AvatarStore(self.images, self.database).reserve(f'env-{number}')
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(executor.map(reserve, range(24)))
        with closing(sqlite3.connect(self.database)) as connection:
            sequence = [r[0] for r in connection.execute('SELECT filename FROM assignments ORDER BY rowid')]
        self.assertEqual(sequence, ['1.png', '2.png', '10.png'] * 8)
        self.assertEqual(len({r.environment for r in reservations}), 24)
        for number, reservation in enumerate(reservations):
            self.assertEqual(self.store.reserve(f'env-{number}'), reservation)
        self.assertEqual(self.store.check_available(), '1.png')

    def test_concurrent_same_environment_only_reserves_once(self):
        for number in (1, 2):
            picture(self.images / f'{number}.png')
        with ThreadPoolExecutor(max_workers=4) as executor:
            reservations = list(executor.map(lambda _: files.AvatarStore(
                self.images, self.database).reserve('same-env'), range(8)))
        self.assertTrue(all(r == reservations[0] for r in reservations))
        self.assertEqual(self.store.check_available(), '2.png')

    def test_corrupt_first_picture_on_wrap_does_not_skip_or_consume(self):
        for number in (1, 2):
            picture(self.images / f'{number}.png')
        first = self.store.reserve('first')
        self.store.reserve('second')
        (self.images / '1.png').write_bytes(b'broken')
        for action in (self.store.check_available, lambda: self.store.reserve('third')):
            with self.assertRaises(files.AvatarError):
                action()
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM assignments').fetchone()[0], 2)
            self.assertEqual(connection.execute('SELECT last_filename FROM pool_cursors').fetchone()[0], '2.png')
        picture(self.images / '1.png')
        self.assertEqual(self.store.reserve('third').filename, '1.png')
        self.assertEqual(self.store.reserve('first'), first)

    def test_missing_or_invalid_cursor_stops_without_resetting_assignments(self):
        picture(self.images / '1.png')
        original = self.store.reserve('first')
        for bad in (None, 'not-a-number', '2.png'):
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute('DELETE FROM pool_cursors')
                if bad is not None:
                    connection.execute('INSERT INTO pool_cursors VALUES (?,?)', (self.store.pool, bad))
            with self.subTest(cursor=bad), self.assertRaises(files.AvatarError):
                self.store.reserve('second')
            self.assertEqual(self.store.reserve('first'), original)
            with closing(sqlite3.connect(self.database)) as connection:
                self.assertEqual(connection.execute('SELECT count(*) FROM assignments').fetchone()[0], 1)

    def test_cursor_write_failure_rolls_back_new_assignment(self):
        for number in (1, 2):
            picture(self.images / f'{number}.png')
        self.store.reserve('first')
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute('''CREATE TRIGGER reject_cursor BEFORE INSERT ON pool_cursors
                BEGIN SELECT RAISE(ABORT, 'fictional write failure'); END''')
        with self.assertRaises(files.AvatarError):
            self.store.reserve('second')
        with closing(sqlite3.connect(self.database)) as connection, connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM assignments').fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT last_filename FROM pool_cursors').fetchone()[0], '1.png')
            connection.execute('DROP TRIGGER reject_cursor')
        self.assertEqual(self.store.reserve('second').filename, '2.png')

    def test_v2_migration_preserves_all_records_and_seeds_each_pool_from_maximum(self):
        self.database.parent.mkdir(parents=True)
        old = []
        statuses = ('saved', 'saving', 'cancelled', 'preview_ready', 'uploading', 'reserved')
        for number, status in zip((10, 1, 2, 3, 4, 5), statuses):
            path = self.images / f'{number}.png'
            picture(path)
            old.append((hashlib.sha256(f'env-{number}'.encode()).hexdigest(), self.store.pool,
                        path.name, hashlib.sha256(path.read_bytes()).hexdigest(), status, 2, 'saved-features'))
        other = self.root / 'other'
        other.mkdir()
        picture(other / '7.png')
        other_store = files.AvatarStore(other, self.database)
        old.append(('f' * 64, other_store.pool, '7.png', 'd' * 64, 'reserved', 0, None))
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute('''CREATE TABLE assignments(environment TEXT PRIMARY KEY,pool TEXT NOT NULL,
                filename TEXT NOT NULL,digest TEXT NOT NULL,status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,expected_signature TEXT,UNIQUE(pool,filename))''')
            connection.executemany('INSERT INTO assignments VALUES (?,?,?,?,?,?,?)', old)
            connection.execute('PRAGMA user_version=2')
        self.assertEqual(self.store.check_available(), '1.png')
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute('SELECT * FROM assignments ORDER BY rowid').fetchall(), old)
            self.assertEqual(dict(connection.execute('SELECT pool,last_filename FROM pool_cursors')),
                             {self.store.pool: '10.png', other_store.pool: '7.png'})
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 3)
        self.assertEqual(self.store.reserve('after-migration').filename, '1.png')
        resumed = self.store.reserve('env-10')
        self.assertEqual(self.store.state(resumed),
                         {'status': 'saved', 'attempts': 2, 'expected_signature': 'saved-features'})
        self.assertEqual(other_store.reserve('other-new').filename, '7.png')

    def test_failed_v2_migration_keeps_original_schema_and_assignments(self):
        self.database.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute('''CREATE TABLE assignments(environment TEXT PRIMARY KEY,pool TEXT NOT NULL,
                filename TEXT NOT NULL,digest TEXT NOT NULL,status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,expected_signature TEXT,UNIQUE(pool,filename))''')
            connection.execute('INSERT INTO assignments VALUES (?,?,?,?,?,?,?)',
                               ('a' * 64, self.store.pool, 'invalid', 'b' * 64, 'saved', 2, 'features'))
            connection.execute('PRAGMA user_version=2')
            before = connection.execute('SELECT * FROM assignments').fetchall()
        with self.assertRaises(files.AvatarError):
            self.store.check_available()
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(connection.execute('SELECT * FROM assignments').fetchall(), before)
            self.assertEqual({r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                             {'assignments'})


class AvatarPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.images = root / 'images'
        self.images.mkdir()
        picture(self.images / '1.png')
        self.store = files.AvatarStore(self.images, root / 'avatar.sqlite3')
        self.reservation = self.store.reserve('fake-env')
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='<!doctype html><body>Offline</body>'))
        self.page = self.context.new_page()
        self.page.goto('https://www.facebook.com/example.surname')

    def fixture(self, *, expanded=False, preview=True, accept='image/*,image/heic', duplicate_input=False, disabled_upload=False):
        duplicate = '<input type=file accept="image/*">' if duplicate_input else ''
        self.page.set_content(f'''<!doctype html><body><h1>Example Surname</h1>
        <button onclick="window.wrongClicks++">Share a thought...</button>
        <div role=button aria-label="Profile picture actions" aria-expanded="{'true' if expanded else 'false'}" tabindex=0>
            <svg role=img aria-label="Profile picture actions"></svg>
        </div>
        <div role=menu aria-label="Profile picture options for viewing and editing your photo" style="display:{'block' if expanded else 'none'}">
            <div role=menuitem tabindex=0>Choose profile picture</div>
        </div>
        <input type=file accept="image/*" style="display:none" id=unrelated>
        <script>
        window.avatarClicks=0;window.chooseClicks=0;window.fileSelections=0;window.saveClicks=0;window.wrongClicks=0;
        const actions=document.querySelector('[aria-label="Profile picture actions"]');
        actions.onclick=()=>{{window.avatarClicks++;const expanded=actions.getAttribute('aria-expanded')==='true';
            actions.setAttribute('aria-expanded',expanded?'false':'true');
            document.querySelector('[role=menu]').style.display=expanded?'none':'block';}};
        document.querySelector('[role=menuitem]').onclick=()=>{{window.chooseClicks++;
            document.querySelector('[role=menu]').style.display='none';
            const dialog=document.createElement('div');dialog.setAttribute('role','dialog');
            dialog.innerHTML=`<div><input accept="{accept}" type=file style="display:none">{duplicate}
                <div role=button aria-label="Upload photo" aria-disabled="{'true' if disabled_upload else 'false'}" tabindex=0>Upload photo</div></div>`;
            document.body.appendChild(dialog);
            dialog.querySelector('[role=button]').onclick=()=>window.wrongClicks++;
            dialog.querySelector('input').onchange=e=>{{window.fileSelections++;const file=e.target.files[0];
                window.selectedFile={{name:file.name,size:file.size,type:file.type}};
                if ({'true' if preview else 'false'}) {{
                    const image=document.createElement('img');image.src=URL.createObjectURL(file);
                    dialog.innerHTML='<h2>Create profile picture</h2><button id=save>Save</button>';
                    dialog.prepend(image);dialog.querySelector('#save').onclick=()=>window.saveClicks++;
                }}
            }};
        }};
        </script></body>''')

    def perform(self):
        return upload.upload_profile_picture(self.page, self.reservation, self.store, timeout_ms=450)

    def test_uploads_assigned_file_and_stops_at_preview_without_save(self):
        self.fixture()
        self.assertEqual(self.perform(), 'preview_ready')
        self.assertEqual(self.page.evaluate('[window.avatarClicks,window.chooseClicks,window.fileSelections,window.saveClicks,window.wrongClicks]'), [1, 1, 1, 0, 0])
        self.assertEqual(self.page.evaluate('window.selectedFile.name'), '1.png')
        self.assertEqual(self.page.evaluate('window.selectedFile.type'), 'image/png')
        with closing(sqlite3.connect(self.store.database)) as connection:
            self.assertEqual(connection.execute('SELECT status FROM assignments').fetchone()[0], 'preview_ready')
        self.assertFalse(self.page.is_closed())

    def test_expanded_menu_is_not_toggled(self):
        self.fixture(expanded=True)
        self.perform()
        self.assertEqual(self.page.evaluate('window.avatarClicks'), 0)

    def test_missing_preview_keeps_assignment_and_does_not_retry_file_selection(self):
        self.fixture(preview=False)
        with self.assertRaises(files.AvatarReviewRequired):
            self.perform()
        self.assertEqual(self.page.evaluate('window.fileSelections'), 1)
        self.assertEqual(self.store.reserve('fake-env'), self.reservation)
        with closing(sqlite3.connect(self.store.database)) as connection:
            self.assertEqual(connection.execute('SELECT status FROM assignments').fetchone()[0], 'uploading')

    def test_duplicate_input_or_wrong_accept_does_not_upload(self):
        for options in ({'duplicate_input': True}, {'accept': 'video/*'}, {'disabled_upload': True}):
            with self.subTest(options=options):
                self.fixture(**options)
                with self.assertRaises(files.AvatarError):
                    self.perform()
                self.assertEqual(self.page.evaluate('window.fileSelections'), 0)

    def test_external_page_is_rejected_before_click(self):
        self.page.goto('https://other.example.test/')
        self.fixture()
        with self.assertRaises(files.AvatarError):
            self.perform()
        self.assertEqual(self.page.evaluate('window.avatarClicks'), 0)

    def test_pre_upload_checkpoint_failure_prevents_file_selection(self):
        self.fixture()
        with patch.object(self.store, 'checkpoint', side_effect=files.AvatarError('无法写入')):
            with self.assertRaises(files.AvatarError):
                self.perform()
        self.assertEqual(self.page.evaluate('window.fileSelections'), 0)

    def test_post_upload_checkpoint_failure_requires_review(self):
        self.fixture()
        save = self.store.checkpoint
        def checkpoint(reservation, status):
            if status == 'preview_ready':
                raise files.AvatarError('无法写入')
            save(reservation, status)
        with patch.object(self.store, 'checkpoint', side_effect=checkpoint):
            with self.assertRaises(files.AvatarReviewRequired):
                self.perform()
        self.assertEqual(self.page.evaluate('window.fileSelections'), 1)
        self.assertEqual(self.page.evaluate('window.saveClicks'), 0)

    def test_existing_preview_is_preserved_without_reupload(self):
        self.fixture()
        self.perform()
        with self.assertRaises(files.AvatarReviewRequired):
            self.perform()
        self.assertEqual(self.page.evaluate('window.fileSelections'), 1)

    def test_replaced_picture_stops_before_any_page_clicks(self):
        self.fixture()
        picture(self.images / '1.png', 'red')
        with self.assertRaises(files.AvatarError):
            self.perform()
        self.assertEqual(self.page.evaluate('window.avatarClicks'), 0)


class AvatarFlowTests(unittest.TestCase):
    def test_unavailable_avatar_stops_before_browser_and_registration(self):
        config = {'full_name': 'Example Surname', 'remark': 'example@example.test', 'email_password': 'fake-password'}
        with patch.object(webmail, 'environment_lock'), patch.object(webmail, 'RegistrationState'), patch.object(
                webmail, 'AvatarStore') as store, patch.object(profiles.AdsPowerProfileClient, 'start_environment') as start, patch.object(
                webmail, 'fill_and_submit_profile') as submit:
            store.return_value.reserve.side_effect = files.AvatarError('用完了')
            with self.assertRaises(files.AvatarError):
                webmail.login_webmail_in_environment('example-env', config, submit_profile=True)
        start.assert_not_called()
        submit.assert_not_called()

    def test_precheck_failure_stops_before_creating_environment(self):
        with patch.object(webmail, 'registration_identity'), patch.object(webmail, 'credentials_from_config'), patch.object(
                webmail, 'AvatarStore') as store, patch.object(profiles, 'create_profile_from_config') as create, patch('sys.stdout', io.StringIO()):
            store.return_value.check_available.side_effect = files.AvatarError('用完了')
            self.assertEqual(webmail.main(['--create-and-login', '--submit-profile']), 7)
        create.assert_not_called()

    def test_busy_environment_does_not_reserve_or_open(self):
        with patch.object(upload, 'environment_lock', side_effect=EnvironmentInUse('占用')), patch.object(
                upload, 'AvatarStore') as store, patch.object(profiles.AdsPowerProfileClient, 'start_environment') as start:
            with self.assertRaises(files.AvatarError):
                upload.upload_avatar_in_environment('example-env', {'full_name': 'Example Surname'})
        store.assert_not_called()
        start.assert_not_called()

    def test_upload_only_never_creates_environment_or_submits_registration(self):
        playwright, browser, page, client, store = [MagicMock() for _ in range(5)]
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        playwright.chromium.connect_over_cdp.return_value = browser
        with patch.object(upload, 'ensure_facebook_notifications_ready', return_value='ready') as ready, patch.object(upload, 'allow_facebook_notifications') as allow, patch.object(upload, 'environment_lock'), patch.object(upload, 'AvatarStore', return_value=store), patch.object(
                profiles, 'AdsPowerProfileClient', return_value=client), patch.object(upload, 'sync_playwright') as factory, patch.object(
                upload, 'bounded_browser_call', side_effect=lambda obj, method, timeout: getattr(obj, method)()), patch.object(
                upload, 'open_own_profile') as navigate, patch.object(upload, 'upload_and_save_profile_picture', return_value='saved') as send:
            factory.return_value.__enter__.return_value = playwright
            self.assertEqual(upload.upload_avatar_in_environment('example-env', {'full_name': 'Example Surname'}), 'saved')
        client.start_environment.assert_called_once_with('example-env')
        allow.assert_called_once_with(browser.contexts[0])
        ready.assert_called_once_with(page)
        client.create_profile.assert_not_called()
        store.reserve.assert_called_once_with('example-env')
        navigate.assert_called_once_with(page, 'Example Surname')
        send.assert_called_once_with(page, store.reserve.return_value, store)
        browser.close.assert_not_called()
        page.close.assert_not_called()

    def test_cli_success_reports_verified_saved_avatar(self):
        output = io.StringIO()
        with patch.object(upload, 'upload_avatar_in_environment', return_value='saved'), patch('sys.stdout', output):
            self.assertEqual(upload.main(['--environment-id', 'example-env']), 0)
        self.assertIn('刷新后图像核对通过', output.getvalue())

    def test_main_cli_passes_custom_directory_and_reports_preview(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(webmail, 'login_webmail_in_environment', return_value=webmail.WebmailLoginResult(
                'example-env', 'logged_in', 'opened', 'submitted_needs_review', 'opened', 'preview_ready')) as login, patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile', '--avatar-directory', 'fake-images']), 0)
        self.assertEqual(login.call_args.kwargs['avatar_directory'], 'fake-images')
        self.assertIn('尚未点击保存', output.getvalue())


if __name__ == '__main__':
    unittest.main()
