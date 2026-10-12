"""兼容旧导入路径；业务实现位于 invitation.totp。"""
import sys
from importlib import import_module

_module = import_module("invitation.totp")

sys.modules[__name__] = _module
