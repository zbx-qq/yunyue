"""兼容旧邀请消费者入口；正式入口是 python -m task_queue.worker。"""
import sys
from importlib import import_module

_executor = import_module("invitation.worker")
_reporting = import_module("task_queue.reporting")
_queue_worker = import_module("task_queue.worker")
if __name__ == "__main__":
    raise SystemExit(_queue_worker.main())
# Old callers still see the same executor object, including patched callbacks.
for _name in ("report_result", "normalize_task_id", "deliver_result", "HEADERS", "REPORT_URL"):
    setattr(_executor, _name, getattr(_reporting, _name))
_executor.main = _queue_worker.main
sys.modules[__name__] = _executor
