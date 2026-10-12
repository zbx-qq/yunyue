"""从环境备注提取有限的 TOTP 候选；不记录密钥或验证码。"""

import base64
import hashlib
import hmac
import re
import struct
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class TotpCandidate:
    secret: str = field(repr=False)
    algorithm: str = "SHA1"
    digits: int = 6
    period: int = 30


def normalize_secret(value, minimum=10):
    secret = re.sub(r"\s+", "", value).upper().rstrip("=")
    if not re.fullmatch(r"[A-Z2-7]{16,104}", secret):
        raise ValueError("无效的 Base32 候选")
    decoded = base64.b32decode(secret + "=" * ((-len(secret)) % 8))
    if not minimum <= len(decoded) <= 64:
        raise ValueError("候选密钥长度不符合约定")
    # 不接受不能完整往返编码的尾部填充位。
    if base64.b32encode(decoded).decode().rstrip("=") != secret:
        raise ValueError("候选密钥编码不规范")
    return secret


def extract_totp_candidates(remark, limit=2):
    if not isinstance(remark, str) or len(remark) > 20000:
        return []
    ranked = []
    for uri in re.findall(r"otpauth://totp/[^\s|;]+", remark, re.IGNORECASE):
        try:
            query = parse_qs(urlsplit(uri).query)
            secret = normalize_secret(query["secret"][0])
            algorithm = query.get("algorithm", ["SHA1"])[0].upper()
            digits = int(query.get("digits", ["6"])[0])
            period = int(query.get("period", ["30"])[0])
            if algorithm not in ("SHA1", "SHA256", "SHA512") or digits not in (6, 8) or not 15 <= period <= 120:
                continue
            ranked.append((0, TotpCandidate(secret, algorithm, digits, period)))
        except (KeyError, ValueError):
            continue
    for segment in re.split(r"[|\r\n;]+", remark):
        segment = segment.strip()
        label = re.fullmatch(r"(?:2fa|totp|otp)(?:[_\s-]*secret)?\s*[:=]\s*([A-Za-z2-7\s=]+)", segment, re.IGNORECASE)
        try:
            if label:
                ranked.append((0, TotpCandidate(normalize_secret(label.group(1)))))
            elif re.fullmatch(r"[A-Z2-7]+(?:\s+[A-Z2-7]+)*", segment):
                # 未标记字段严格保留原大小写，不把混合大小写密码转成候选。
                compact = re.sub(r"\s+", "", segment)
                if len(compact) in (32, 52, 64):
                    ranked.append((1 if re.search(r"\s", segment) else 2,
                                   TotpCandidate(normalize_secret(segment, minimum=20))))
        except ValueError:
            continue
    result, seen = [], set()
    for _, candidate in sorted(ranked, key=lambda item: item[0]):
        # 同一个密钥无论怎样分组/标记，只尝试一次。
        if candidate.secret not in seen:
            result.append(candidate)
            seen.add(candidate.secret)
        if len(result) >= limit:
            break
    return result


def generate_totp(candidate, timestamp=None):
    timestamp = time.time() if timestamp is None else timestamp
    key = base64.b32decode(candidate.secret + "=" * ((-len(candidate.secret)) % 8))
    counter = int(timestamp) // candidate.period
    digest = hmac.new(key, struct.pack(">Q", counter), getattr(hashlib, candidate.algorithm.lower())).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return str(number % (10 ** candidate.digits)).zfill(candidate.digits)
