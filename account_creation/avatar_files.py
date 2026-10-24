"""按数字文件名循环分配本地图片；同环境保留原分配及上传检查点。"""
import hashlib
import io
import os
import re
import sqlite3
import warnings
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from account_creation.avatar_verification import parse_signature
from shared.paths import PROJECT_ROOT


DEFAULT_AVATAR_DIRECTORY = Path(r'C:\Users\Admin\Desktop\picture\Custom')
IMAGE_NAME = re.compile(r'^([0-9]+)\.(png|jpe?g|webp|bmp)$', re.I)
FORMATS = {'png': 'PNG', 'jpg': 'JPEG', 'jpeg': 'JPEG', 'webp': 'WEBP', 'bmp': 'BMP'}
MIME = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'BMP': 'image/bmp'}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_SOURCE_PIXELS = 64_000_000
UPLOAD_MAX_EDGE = 2048
MAX_UPLOAD_ATTEMPTS = 3
AVATAR_STATES = {'reserved', 'uploading', 'preview_ready', 'cancelled', 'saving', 'saved'}
ASSIGNMENT_COLUMNS = {'environment', 'pool', 'filename', 'digest', 'status', 'attempts', 'expected_signature'}
_COORDINATED_IMAGES = ContextVar('account_creation_coordinated_images', default=None)


@contextmanager
def coordinated_images(allocator):
    """Only explicitly configured cluster callers use a central image reservation."""
    token = _COORDINATED_IMAGES.set(allocator)
    try:
        yield
    finally:
        _COORDINATED_IMAGES.reset(token)


class AvatarError(RuntimeError):
    """头像文件或分配记录无效，不附带原始异常或用户资料。"""


class AvatarReviewRequired(AvatarError):
    """上传已经开始或页面结果未确认，保留原分配供人工核查。"""


@dataclass(frozen=True)
class AvatarReservation:
    pool: str = field(repr=False)
    environment: str = field(repr=False)
    filename: str
    digest: str = field(repr=False)


def _number(filename):
    match = IMAGE_NAME.fullmatch(filename)
    if not match or int(match[1]) < 1:
        raise AvatarError('头像请按正整数命名，例如 1.png、2.png、10.png')
    return int(match[1])


def image_payload(path, expected_digest=None):
    """验证原图摘要；超尺寸图片仅在内存生成等比上传副本，原文件不变。"""
    try:
        _number(path.name)
        if path.is_symlink() or not path.is_file():
            raise AvatarError('已分配头像缺失或不是普通文件，请恢复原图，不会自动换图')
        with path.open('rb') as handle:
            content = handle.read(MAX_IMAGE_BYTES + 1)
        if not content or len(content) > MAX_IMAGE_BYTES:
            raise AvatarError('头像为空或超过 20 MB，请检查顺序中的图片')
        digest = hashlib.sha256(content).hexdigest()
        if expected_digest is not None and digest != expected_digest:
            raise AvatarError('已分配头像内容已改变，请恢复原图，不会自动换图')
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as picture:
                if (picture.format != FORMATS[path.suffix[1:].lower()]
                        or picture.width * picture.height > MAX_SOURCE_PIXELS
                        or getattr(picture, 'n_frames', 1) != 1):
                    raise AvatarError('头像格式、尺寸或帧数不符合要求，请检查顺序中的图片')
                kind = picture.format
                picture.verify()
            with Image.open(io.BytesIO(content)) as picture:
                picture.load()
                if picture.width * picture.height > MAX_IMAGE_PIXELS:
                    picture.thumbnail((UPLOAD_MAX_EDGE, UPLOAD_MAX_EDGE), Image.Resampling.LANCZOS)
                    if kind == 'JPEG' and picture.mode not in ('RGB', 'L'):
                        picture = picture.convert('RGB')
                    output = io.BytesIO()
                    options = {'quality': 90} if kind in ('JPEG', 'WEBP') else {}
                    picture.save(output, format=kind, **options)
                    content = output.getvalue()
                    if not content or len(content) > MAX_IMAGE_BYTES:
                        raise AvatarError('头像上传副本为空或超过 20 MB，请检查顺序中的图片')
        return {'name': path.name, 'mimeType': MIME[kind], 'buffer': content}, digest
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise AvatarError('头像无法完整读取，请检查顺序中的图片；不会跳过或换图') from None


class AvatarStore:
    def __init__(self, directory=DEFAULT_AVATAR_DIRECTORY, database=None):
        self.directory = Path(directory).resolve()
        self.pool = hashlib.sha256(os.path.normcase(str(self.directory)).encode('utf-8')).hexdigest()
        self.database = Path(database) if database is not None else PROJECT_ROOT / 'work/account_creation/avatars.sqlite3'

    @contextmanager
    def _transaction(self):
        connection = None
        try:
            self.database.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.database, timeout=5, isolation_level=None)
            connection.execute('BEGIN IMMEDIATE')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                if connection.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]:
                    raise AvatarError('头像分配库格式不匹配，请人工核查')
                connection.execute('''CREATE TABLE assignments (
                    environment TEXT PRIMARY KEY, pool TEXT NOT NULL, filename TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL,
                    UNIQUE(pool, filename))''')
                connection.execute('PRAGMA user_version=1')
                version = 1
            if version == 1:
                connection.execute('ALTER TABLE assignments ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0')
                connection.execute('ALTER TABLE assignments ADD COLUMN expected_signature TEXT')
                connection.execute('PRAGMA user_version=2')
                version = 2
            if version == 2:
                if {r[1] for r in connection.execute('PRAGMA table_info(assignments)')} != ASSIGNMENT_COLUMNS:
                    raise AvatarError('头像分配库字段不匹配，请人工核查')
                # 只解除跨环境文件唯一约束，原环境/摘要/状态/重传预算/特征逐项保留。
                connection.execute('''CREATE TABLE assignments_v3 (
                    environment TEXT PRIMARY KEY, pool TEXT NOT NULL, filename TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, expected_signature TEXT)''')
                connection.execute('''INSERT INTO assignments_v3
                    SELECT environment,pool,filename,digest,status,attempts,expected_signature FROM assignments''')
                connection.execute('''CREATE TABLE pool_cursors (
                    pool TEXT PRIMARY KEY, last_filename TEXT NOT NULL)''')
                # v1/v2 尚未循环，原最大编号就是该目录已分配到的位置。
                cursors = {}
                for pool, filename in connection.execute('SELECT pool,filename FROM assignments'):
                    number = _number(filename)
                    if pool not in cursors or number > _number(cursors[pool]):
                        cursors[pool] = filename
                connection.executemany('INSERT INTO pool_cursors VALUES (?,?)', cursors.items())
                connection.execute('DROP TABLE assignments')
                connection.execute('ALTER TABLE assignments_v3 RENAME TO assignments')
                connection.execute('CREATE INDEX assignments_pool ON assignments(pool,filename)')
                connection.execute('PRAGMA user_version=3')
            elif version != 3:
                raise AvatarError('头像分配库版本不匹配，请人工核查')
            yield connection
            connection.commit()
        except (sqlite3.Error, OSError):
            raise AvatarError('无法读取或保存头像分配记录，本次停止，不会自动重新分配') from None
        finally:
            if connection is not None:
                connection.close()  # 未提交的事务由 SQLite 回滚。

    def _candidates(self):
        if not self.directory.is_dir():
            raise AvatarError('头像文件夹不存在，请检查头像目录')
        try:
            images = [p for p in self.directory.iterdir() if IMAGE_NAME.fullmatch(p.name)]
            images.sort(key=lambda p: (_number(p.name), p.name.casefold()))
            numbers = [_number(p.name) for p in images]
            if len(set(numbers)) != len(numbers):
                raise AvatarError('头像有重复数字编号，请每个编号只保留一张图片')
            return images
        except OSError:
            raise AvatarError('头像文件夹无法读取，请检查目录权限') from None

    def check_available(self):
        """创建新环境前预检查，不占用图片；实际分配时再次检查。"""
        return self._prepare(None)

    def reserve(self, environment_id):
        if not isinstance(environment_id, str) or not environment_id.strip():
            raise AvatarError('头像分配需要明确环境 ID')
        allocator = _COORDINATED_IMAGES.get()
        assigned = None
        if allocator is not None:
            kind = 'cover' if self.database.stem == 'covers' else 'avatar'
            assigned = allocator(kind, environment_id)
            if (not isinstance(assigned, dict) or set(assigned) != {'filename', 'digest'}
                    or not isinstance(assigned['filename'], str)
                    or Path(assigned['filename']).name != assigned['filename']
                    or not isinstance(assigned['digest'], str)
                    or not re.fullmatch(r'[a-f0-9]{64}', assigned['digest'])):
                raise AvatarError('统一图片分配响应无效，未使用本地替代图片')
        return self._prepare(hashlib.sha256(environment_id.strip().encode('utf-8')).hexdigest(), assigned=assigned)

    def _prepare(self, environment, *, assigned=None):
        with self._transaction() as connection:
            row = connection.execute('SELECT pool, filename, digest, status FROM assignments WHERE environment=?', (environment,)).fetchone()
            if row is not None:
                pool, filename, digest, status = row
                if pool != self.pool or status not in AVATAR_STATES:
                    raise AvatarError('该环境已有其他目录或异常状态的头像分配，请人工核查')
                if assigned and (filename, digest) != (assigned['filename'], assigned['digest']):
                    raise AvatarError('统一分配与原图片断点不一致，保留原分配')
                _number(filename)
                image_payload(self.directory / filename, digest)
                return AvatarReservation(pool, environment, filename, digest)
            cursor = connection.execute('SELECT last_filename FROM pool_cursors WHERE pool=?', (self.pool,)).fetchone()
            if cursor is None:
                if connection.execute('SELECT 1 FROM assignments WHERE pool=? LIMIT 1', (self.pool,)).fetchone():
                    raise AvatarError('头像循环位置缺失，请核查原分配记录')
                last = 0
            else:
                last = _number(cursor[0])
                if not connection.execute('SELECT 1 FROM assignments WHERE pool=? AND filename=? LIMIT 1',
                                          (self.pool, cursor[0])).fetchone():
                    raise AvatarError('头像循环位置与原分配不一致，请人工核查')
            candidates = self._candidates()
            if not candidates:
                raise AvatarError('没有可用数字编号头像，请检查图片目录')
            if assigned:
                selected = next((p for p in candidates if p.name == assigned['filename']), None)
                if selected is None:
                    raise AvatarError('统一分配的图片在本机缺失，不替换其他图片')
            else:
                selected = next((p for p in candidates if _number(p.name) > last), candidates[0])
            _, digest = image_payload(selected, assigned['digest'] if assigned else None)
            if environment is None:
                return selected.name
            connection.execute('INSERT INTO assignments (environment,pool,filename,digest,status) VALUES (?,?,?,?,?)',
                               (environment, self.pool, selected.name, digest, 'reserved'))
            connection.execute('''INSERT INTO pool_cursors(pool,last_filename) VALUES (?,?)
                ON CONFLICT(pool) DO UPDATE SET last_filename=excluded.last_filename''',
                               (self.pool, selected.name))
            return AvatarReservation(self.pool, environment, selected.name, digest)

    def payload(self, reservation):
        if reservation.pool != self.pool:
            raise AvatarError('头像分配与当前目录不一致')
        _number(reservation.filename)
        return image_payload(self.directory / reservation.filename, reservation.digest)[0]

    def _record(self, connection, reservation):
        row = connection.execute('SELECT pool,filename,digest,status,attempts,expected_signature FROM assignments WHERE environment=?',
                                 (reservation.environment,)).fetchone()
        if row is None or row[:3] != (reservation.pool, reservation.filename, reservation.digest):
            raise AvatarError('头像分配记录不匹配，本次停止')
        if row[3] not in AVATAR_STATES or type(row[4]) is not int or not 0 <= row[4] <= MAX_UPLOAD_ATTEMPTS:
            raise AvatarError('头像分配状态异常，请人工核查')
        return {'status': row[3], 'attempts': row[4], 'expected_signature': row[5]}

    def state(self, reservation):
        with self._transaction() as connection:
            return self._record(connection, reservation)

    def remember_preview(self, reservation, signature):
        try:
            parse_signature(signature)
        except ValueError:
            raise AvatarError('头像预览核对特征无效，未开始保存') from None
        with self._transaction() as connection:
            if self._record(connection, reservation)['status'] != 'preview_ready':
                raise AvatarError('尚未确认头像预览，未开始保存')
            connection.execute('UPDATE assignments SET expected_signature=? WHERE environment=?', (signature, reservation.environment))

    def checkpoint(self, reservation, status, *, confirmed_failure=False):
        if status not in AVATAR_STATES - {'reserved'}:
            raise AvatarError('头像检查点状态无效')
        with self._transaction() as connection:
            record = self._record(connection, reservation)
            previous = record['status']
            if status == 'uploading':
                if previous in {'saving', 'saved'}:
                    raise AvatarReviewRequired('该头像已有保存记录，先核查结果，不会重新上传或保存')
                if record['attempts'] >= MAX_UPLOAD_ATTEMPTS:
                    raise AvatarError('同一头像已达到首次加两次重传上限，请人工核查')
                connection.execute('UPDATE assignments SET attempts=attempts+1, expected_signature=NULL WHERE environment=?',
                                   (reservation.environment,))
            if status == 'preview_ready' and previous != 'uploading':
                raise AvatarError('头像上传检查点顺序无效')
            if status == 'cancelled' and (previous not in {'uploading', 'preview_ready', 'saving'}
                                          or previous == 'saving' and not confirmed_failure):
                raise AvatarReviewRequired('头像保存结果未明确失败，不能取消后重传')
            if status == 'saving' and previous != 'preview_ready':
                raise AvatarReviewRequired('已有或缺少保存检查点，禁止再次点击 Save')
            if status == 'saved' and previous not in {'saving', 'saved'}:
                raise AvatarReviewRequired('头像保存检查点顺序无效')
            if status in {'saving', 'saved'}:
                try:
                    parse_signature(record['expected_signature'])
                except ValueError:
                    raise AvatarReviewRequired('缺少可靠的头像核对特征，不能自动保存或报告成功') from None
            connection.execute('UPDATE assignments SET status=? WHERE environment=?', (status, reservation.environment))
