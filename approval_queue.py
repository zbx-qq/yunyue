"""兼容旧导入路径；业务实现位于 task_queue.store。"""
import sys
from importlib import import_module

_module = import_module("task_queue.store")

sys.modules[__name__] = _module
