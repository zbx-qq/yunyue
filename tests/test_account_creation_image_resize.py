import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from account_creation import avatar_files as files
from account_creation.cover_files import CoverStore


class UploadCopyTests(unittest.TestCase):
    def test_large_copy_preserves_source_digest_format_aspect_and_retry(self):
        for extension, mode in [('jpg', 'RGB'), ('png', 'RGBA'), ('webp', 'RGB'), ('bmp', 'RGB')]:
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path = root / ('1.' + extension)
                Image.new(mode, (160, 80), 'blue').save(path)
                original = path.read_bytes()
                digest = hashlib.sha256(original).hexdigest()
                with patch.object(files, 'MAX_IMAGE_PIXELS', 1000), patch.object(files, 'UPLOAD_MAX_EDGE', 64):
                    payload, actual = files.image_payload(path, digest)
                    self.assertEqual(actual, digest)
                    self.assertEqual(files.image_payload(path, digest)[0]['buffer'], payload['buffer'])
                    with Image.open(io.BytesIO(payload['buffer'])) as image:
                        image.load()
                        self.assertEqual(image.size, (64, 32))
                        self.assertEqual(image.format, files.FORMATS[extension])
                    self.assertEqual(payload['mimeType'], files.MIME[files.FORMATS[extension]])
                    self.assertEqual(path.read_bytes(), original)
                    with self.assertRaises(files.AvatarError):
                        files.image_payload(path, '0' * 64)

    def test_small_file_is_byte_for_byte_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / '1.png'
            Image.new('RGB', (32, 32)).save(path)
            self.assertEqual(files.image_payload(path)[0]['buffer'], path.read_bytes())

    def test_source_ceiling_still_rejects_without_advancing_cursor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            Image.new('RGB', (160, 80)).save(root / '1.png')
            store = files.AvatarStore(root, root / 'state.sqlite3')
            with patch.object(files, 'MAX_SOURCE_PIXELS', 1000), self.assertRaises(files.AvatarError):
                store.check_available()
            with store._transaction() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM pool_cursors').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT count(*) FROM assignments').fetchone()[0], 0)

    def test_existing_reservation_and_cover_use_original_digest(self):
        for store_type in (files.AvatarStore, CoverStore):
            with self.subTest(store=store_type), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path = root / '1.jpg'
                Image.new('RGB', (160, 80), 'red').save(path)
                store = store_type(root, root / 'state.sqlite3')
                reservation = store.reserve('example-environment')
                with patch.object(files, 'MAX_IMAGE_PIXELS', 1000), patch.object(files, 'UPLOAD_MAX_EDGE', 64):
                    self.assertEqual(store.reserve('example-environment'), reservation)
                    payload = store.payload(reservation)
                    with Image.open(io.BytesIO(payload['buffer'])) as image:
                        self.assertEqual(image.size, (64, 32))
                    self.assertEqual(reservation.digest, hashlib.sha256(path.read_bytes()).hexdigest())
                    self.assertEqual(store.check_available(), '1.jpg')


if __name__ == '__main__':
    unittest.main()
