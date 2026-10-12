"""兼容旧导入路径；业务实现位于 billing.test_secrets。"""
import sys
from importlib import import_module

_module = import_module("billing.test_secrets")

if __name__ == "__main__":
    raise SystemExit(_module.main())

sys.modules[__name__] = _module
