"""兼容旧导入路径；业务实现位于 invitation.approval。"""
import sys
from importlib import import_module

_module = import_module("invitation.approval")

sys.modules[__name__] = _module
