"""独立测试卡数据的 Windows 当前用户 DPAPI 存储；不输出明文。"""

import ctypes
from ctypes import wintypes
import json
import getpass
import os
from pathlib import Path
import sys
import warnings

from billing.card_details import card_details_targets


class TestCardDataError(RuntimeError):
    """加密测试数据无法使用。"""


def default_data_path():
    local_data = os.environ.get("LOCALAPPDATA")
    if not local_data:
        raise TestCardDataError("无法确定本机测试数据目录")
    return Path(local_data) / "WeWallBillingTest" / "card_data.dpapi"


def _crypt(data, decrypt=False):
    if sys.platform != "win32":
        raise TestCardDataError("加密测试数据仅支持 Windows")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    free = kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN；未设 LOCAL_MACHINE，仅当前 Windows 用户可解密。
        if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
            raise TestCardDataError("本机测试数据加密或解密失败")
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(buffer, 0, len(data))
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            free(ctypes.cast(output.data, ctypes.c_void_p))


def _validated_card(payload):
    if not isinstance(payload, dict):
        raise TestCardDataError("测试卡数据格式无效")
    try:
        targets = card_details_targets({"card_number": payload.get("card_no"),
                                        "expiry": payload.get("expired_at"),
                                        "cvv": payload.get("cvv")}, require_name=False)
    except Exception:
        raise TestCardDataError("测试卡数据格式无效") from None
    return {"card_no": targets["card_number"], "expired_at": targets["expiry"], "cvv": targets["cvv"]}


def save_test_card_data(payload, path=None):
    card = _validated_card(payload)
    encrypted = _crypt(json.dumps({"format": "billing-card-test-v1", "card": card}).encode("utf-8"))
    target = default_data_path() if path is None else Path(path)
    temporary = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(encrypted)
        temporary.replace(target)
    except OSError:
        raise TestCardDataError("加密测试卡数据保存失败") from None


def load_test_card_data(path=None):
    target = default_data_path() if path is None else Path(path)
    try:
        encrypted = target.read_bytes()
        if not 1 <= len(encrypted) <= 65536:
            raise ValueError()
        stored = json.loads(_crypt(encrypted, decrypt=True))
        if not isinstance(stored, dict) or stored.get("format") != "billing-card-test-v1":
            raise ValueError()
        return _validated_card(stored.get("card"))
    except Exception:
        raise TestCardDataError("无法读取本机加密测试卡数据；尚未启动浏览器流程") from None


def main():
    # 本机终端输入或维护管道写入；明文不作为命令行参数、不写临时文件。
    mode = sys.argv[1:]
    if mode not in (["--write-stdin"], ["--interactive"]):
        return 1
    try:
        if mode == ["--interactive"]:
            if not sys.stdin.isatty():
                print("请在本机终端运行修改入口，不能通过管道交互输入。", flush=True)
                return 1
            print("修改本机测试卡信息：输入不显示字符，每项输入完成后按回车；Ctrl+C 取消。", flush=True)
            # 禁止 getpass 在隐藏输入不可用时回退为明文回显。
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                payload = {
                    "card_no": getpass.getpass("卡号："),
                    "cvv": getpass.getpass("CVV："),
                    "expired_at": getpass.getpass("有效期（MM/YY）："),
                }
        else:
            raw = sys.stdin.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            payload = json.loads(raw)
        save_test_card_data(payload)
        if load_test_card_data() != _validated_card(payload):
            raise TestCardDataError("加密测试数据核验失败")
    except KeyboardInterrupt:
        print("输入已取消；未启动浏览器流程。", flush=True)
        return 1
    except Exception:
        print("加密测试数据配置失败", flush=True)
        return 1
    print("加密测试数据已配置", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
