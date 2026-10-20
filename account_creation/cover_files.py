"""背景图复用文件校验和循环分配，使用独立数据库、循环位置及业务错误。"""
from pathlib import Path

from account_creation.avatar_files import AvatarError, AvatarReviewRequired, AvatarStore
from shared.paths import PROJECT_ROOT


DEFAULT_BACKGROUND_DIRECTORY = Path(r'C:\Users\Admin\Desktop\picture\background')


class CoverError(RuntimeError):
    """背景图文件、分配或上传前错误。"""


class CoverReviewRequired(CoverError):
    """背景图上传/保存结果不明，保留页面和分配记录。"""


class CoverStore:
    def __init__(self, directory=DEFAULT_BACKGROUND_DIRECTORY, database=None):
        database = PROJECT_ROOT / 'work/account_creation/covers.sqlite3' if database is None else database
        self._files = AvatarStore(directory, database)
        self.directory, self.database = self._files.directory, self._files.database

    def _call(self, method, *args, **kwargs):
        try:
            return getattr(self._files, method)(*args, **kwargs)
        except AvatarReviewRequired as exc:
            raise CoverReviewRequired(str(exc).replace('头像', '背景图')) from None
        except AvatarError as exc:
            raise CoverError(str(exc).replace('头像', '背景图')) from None

    def reserve(self, environment_id):
        return self._call('reserve', environment_id)

    def check_available(self):
        return self._call('check_available')

    def payload(self, reservation):
        return self._call('payload', reservation)

    def state(self, reservation):
        return self._call('state', reservation)

    def remember_preview(self, reservation, signature):
        return self._call('remember_preview', reservation, signature)

    def checkpoint(self, reservation, status):
        return self._call('checkpoint', reservation, status)
