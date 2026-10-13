"""绑卡待执行载荷加密：随机本机密钥由当前 Windows 用户 DPAPI 保护。"""
import hashlib
import hmac
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from billing.test_secrets import _crypt


class TaskVault:
    def __init__(self, key):
        if len(key) != 32:
            raise ValueError('任务存储密钥不可用')
        self._key = key

    @classmethod
    def load(cls, path):
        path = Path(path)
        try:
            if not path.exists():
                protected = _crypt(os.urandom(32))
                # 调用方持有数据库写事务，串行创建；不会覆盖已有密钥。
                with path.open('xb') as stream:
                    stream.write(protected)
                    stream.flush()
                    os.fsync(stream.fileno())
            return cls(_crypt(path.read_bytes(), decrypt=True))
        except Exception:
            raise RuntimeError('本机任务加密存储不可用') from None

    def fingerprint(self, canonical):
        return hmac.new(self._key, b'billing-dedupe-v1\0' + canonical, hashlib.sha256).hexdigest()

    def seal(self, canonical, receipt):
        nonce = os.urandom(12)
        return nonce + AESGCM(self._key).encrypt(nonce, canonical, receipt.encode('ascii'))

    def open(self, ciphertext, receipt):
        try:
            return AESGCM(self._key).decrypt(ciphertext[:12], ciphertext[12:], receipt.encode('ascii'))
        except Exception:
            raise RuntimeError('任务载荷解密失败') from None
