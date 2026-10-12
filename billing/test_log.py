"""只记录流程主动输出的安全消息，不捕获浏览器异常原文或页面数据。"""
from shared.paths import PROJECT_ROOT

import builtins
from datetime import datetime
from pathlib import Path


DEFAULT_LOG_PATH = PROJECT_ROOT / "logs" / "bank-card-test.log"
_log_path = None


def enable_file_logging(path=None):
    global _log_path
    target = DEFAULT_LOG_PATH if path is None else Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8"):
        pass
    _log_path = target
    return target


def emit(*items, sep=" ", end="\n", flush=True):
    message = sep.join(str(item) for item in items)
    if _log_path is not None:
        try:
            with _log_path.open("a", encoding="utf-8") as log:
                log.write(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {message}\n")
        except OSError:
            builtins.print("测试日志写入失败，请查看启动窗口输出。", flush=True)
    builtins.print(message, end=end, flush=flush)
