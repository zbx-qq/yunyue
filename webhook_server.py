"""兼容旧导入路径；业务实现位于 task_queue.webhook。"""
import sys
from importlib import import_module

_module = import_module("task_queue.webhook")

if __name__ == "__main__":
    raise SystemExit(_module.main())

sys.modules[__name__] = _module
