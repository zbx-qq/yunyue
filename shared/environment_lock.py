"""跨进程环境互斥；进程退出时由操作系统释放，不记录环境明文。"""
import hashlib
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from shared.paths import PROJECT_ROOT

LOCK_DIRECTORY = PROJECT_ROOT / 'work/environment_locks'


class EnvironmentInUse(RuntimeError):
    pass


@contextmanager
def environment_lock(environment_id, directory=None, busy_error=EnvironmentInUse):
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise ValueError('无效的环境标识')
    directory = Path(directory or LOCK_DIRECTORY)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(environment_id.strip().encode('utf-8')).hexdigest() + '.lock')
    with path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        acquired = False
        try:
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                raise busy_error('该环境已被其他业务占用') from None
            yield
        finally:
            if acquired:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def environment_locks(environment_ids, directory=None):
    with ExitStack() as stack:
        for environment in sorted(set(environment_ids)):
            stack.enter_context(environment_lock(environment, directory))
        yield


def call_in_environment(executor, environment, *args, busy_error=EnvironmentInUse, **kwargs):
    with environment_lock(environment, busy_error=busy_error):
        return executor(environment, *args, **kwargs)
