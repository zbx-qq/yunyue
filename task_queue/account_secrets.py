"""独立账号队列的 Windows 当前用户 DPAPI；任务 ID 作为绑定熵。"""
import ctypes
import json
import sys
from ctypes import wintypes


class AccountSecretError(RuntimeError):
    pass


class AccountCipher:
    def _crypt(self, data, task_id, decrypt=False):
        if sys.platform != 'win32':
            raise AccountSecretError('账号队列凭据存储需要 Windows 当前用户 DPAPI')

        class Blob(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
        free = ctypes.WinDLL('kernel32', use_last_error=True).LocalFree
        free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
        function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        function.restype = wintypes.BOOL
        buf = ctypes.create_string_buffer(data)
        entropy = task_id.encode('ascii')
        salt = ctypes.create_string_buffer(entropy)
        source = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        extra = Blob(len(entropy), ctypes.cast(salt, ctypes.POINTER(ctypes.c_ubyte)))
        output = Blob()
        try:
            if not function(ctypes.byref(source), None, ctypes.byref(extra), None, None, 1, ctypes.byref(output)):
                raise AccountSecretError('账号凭据加解密失败，禁止绕过原记录')
            return ctypes.string_at(output.data, output.size)
        finally:
            ctypes.memset(buf, 0, len(data))
            if output.data:
                ctypes.memset(output.data, 0, output.size)
                free(ctypes.cast(output.data, ctypes.c_void_p))

    def seal(self, payload, task_id):
        return self._crypt(json.dumps(payload, ensure_ascii=False).encode('utf-8'), task_id)

    def open(self, blob, task_id):
        try:
            return json.loads(self._crypt(blob, task_id, decrypt=True).decode('utf-8'))
        except (ValueError, UnicodeError):
            raise AccountSecretError('账号凭据损坏，禁止重建任务') from None
