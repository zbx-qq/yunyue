"""审批任务的控制台和轮转文件日志。"""
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from shared.paths import PROJECT_ROOT
from shared.runtime import LOGGER, LOG_TASK_ID

LOG_FILE = PROJECT_ROOT / "logs" / "automation.log"

class TaskLogFilter(logging.Filter):
    def filter(self, record):
        record.task_id = LOG_TASK_ID.get()
        return True

def setup_logging(level="INFO"):
    """UTF-8 控制台和文件日志，单个文件最多 5 MB，保留 5 份历史文件。"""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    console_handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | task=%(task_id)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S +08:00",
    )
    # 使用 Asia/Shanghai 对应的 UTC+08:00，避免日志受主机时区设置影响。
    formatter.converter = lambda timestamp: time.gmtime(timestamp + 8 * 60 * 60)
    for handler in LOGGER.handlers[:]:
        LOGGER.removeHandler(handler)
        handler.close()
    LOGGER.filters.clear()
    LOGGER.addFilter(TaskLogFilter())
    LOGGER.setLevel(level)
    LOGGER.propagate = False
    for handler in (console_handler, file_handler):
        handler.setFormatter(formatter)
        LOGGER.addHandler(handler)
