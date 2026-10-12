"""队列运行时上下文；不混入原始业务推送。"""
import logging
from contextvars import ContextVar

LOGGER = logging.getLogger("automation")
LOG_TASK_ID = ContextVar("automation_task_id", default="-")
TASK_RUNTIME = ContextVar("task_runtime", default=None)
