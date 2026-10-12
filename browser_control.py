"""兼容旧导入路径；业务实现位于 shared.browser_control。"""
import sys
from importlib import import_module

_module = import_module("shared.browser_control")

sys.modules[__name__] = _module
