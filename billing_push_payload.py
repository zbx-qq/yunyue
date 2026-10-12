"""兼容旧导入路径；业务实现位于 billing.push_payload。"""
import sys
from importlib import import_module

_module = import_module("billing.push_payload")

sys.modules[__name__] = _module
