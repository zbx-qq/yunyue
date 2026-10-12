"""兼容旧导入路径；业务实现位于 billing.test_log。"""
import sys
from importlib import import_module

_module = import_module("billing.test_log")

sys.modules[__name__] = _module
