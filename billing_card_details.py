"""兼容旧导入路径；业务实现位于 billing.card_details。"""
import sys
from importlib import import_module

_module = import_module("billing.card_details")

sys.modules[__name__] = _module
