"""兼容旧导入路径；业务实现位于 billing.payment_method。"""
import sys
from importlib import import_module

_module = import_module("billing.payment_method")

sys.modules[__name__] = _module
