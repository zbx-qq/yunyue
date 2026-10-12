"""两个接收接口共同使用的鉴权、IP 检查、AES-GCM 和推送信封解析。"""
import base64
import binascii
import ipaddress
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import g, request

DEFAULT_CONFIG_DIR = Path.home() / "Desktop" / "Webhook接口配置"
MAX_BODY_BYTES = 1024 * 1024
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
EVENT_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")

class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message

def read_access_files(config_dir):
    """每次请求重新读取；启用白名单时，空名单或错误配置不放行。"""
    try:
        settings = json.loads((config_dir / "服务配置.json").read_text(encoding="utf-8-sig"))
        provider = settings["tunnel_provider"]
        if provider != "cloudflare":
            raise ValueError("tunnel_provider 必须是 cloudflare")
        base_url = settings.get("public_base_url") or settings.get("temporary_base_url")
        parsed_url = urlsplit(base_url or "")
        if (parsed_url.scheme != "https" or not parsed_url.hostname or
                parsed_url.port is not None or parsed_url.username or parsed_url.password or
                parsed_url.path not in {"", "/"} or parsed_url.query or parsed_url.fragment):
            raise ValueError("当前隧道的公网地址未正确配置")
        token = (config_dir / "调用密钥.txt").read_text(encoding="utf-8-sig").strip()
        if len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("调用密钥须为至少 32 个 ASCII 非空白字符")
        whitelist_enabled = settings.get("ip_whitelist_enabled", True)
        if not isinstance(whitelist_enabled, bool):
            raise ValueError("ip_whitelist_enabled 必须是 JSON 布尔值 true 或 false")
        networks = []
        if whitelist_enabled:
            lines = (config_dir / "访问白名单.txt").read_text(encoding="utf-8-sig").splitlines()
            for number, line in enumerate(lines, 1):
                value = line.partition("#")[0].strip()
                if not value:
                    continue
                try:
                    networks.append(ipaddress.ip_network(value, strict=True))
                except ValueError as exc:
                    raise ValueError(f"白名单第 {number} 行格式错误") from exc
        return provider, token, networks, parsed_url.hostname.lower(), whitelist_enabled
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ApiError(503, "access_config_error", "访问配置不可用，请联系接口管理员") from exc

def visitor_ip():
    # 本服务只绑定回环地址，只有本机隧道代理可以接入。
    try:
        if not ipaddress.ip_address(request.remote_addr).is_loopback:
            raise ValueError("非回环代理")
        raw_ip = request.headers.get("CF-Connecting-IP", "")
        address = ipaddress.ip_address(raw_ip.strip())
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address
    except (ValueError, TypeError):
        raise ApiError(403, "source_ip_missing", "无法确认来源 IP，请通过公网隧道访问")

def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 存在重复字段")
        result[key] = value
    return result

def reject_nonfinite(value):
    raise ValueError("JSON 不允许 NaN 或 Infinity")

def decrypt_payload(encoded, config_dir):
    """按 Base64(12 字节 IV + GCM 密文 + 16 字节 tag) 解密，AAD 为空。"""
    try:
        key = (Path(config_dir) / "AES密钥.txt").read_text(encoding="utf-8-sig").strip().encode("utf-8")
        if len(key) != 32:
            raise ValueError("AES 密钥必须为 32 字节")
    except (OSError, UnicodeError, ValueError) as exc:
        raise ApiError(503, "encryption_config_error", "解密配置不可用，请联系接口管理员") from exc

    try:
        packed = base64.b64decode(encoded.encode("ascii"), validate=True)
        if len(packed) < 28:
            raise ValueError("密文长度无效")
        # AESGCM 接收 密文 || tag；认证通过后才返回明文，不执行 PKCS7。
        plaintext = AESGCM(key).decrypt(packed[:12], packed[12:], b"")
        return json.loads(plaintext.decode("utf-8"),
                          object_pairs_hook=reject_duplicate_keys,
                          parse_constant=reject_nonfinite)
    except (InvalidTag, ValueError, UnicodeError, binascii.Error, RecursionError) as exc:
        # 不向调用者区分密钥、认证标签、UTF-8 或 JSON 错误。
        raise ApiError(400, "invalid_encrypted_payload", "密文无效或无法解密，请检查双方加密约定") from exc

def parse_payload(config_dir):
    if request.mimetype != "application/json":
        raise ApiError(415, "unsupported_media_type", "Content-Type 必须为 application/json")
    if request.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ApiError(415, "unsupported_encoding", "请求体必须为未压缩的 UTF-8 JSON")
    try:
        payload = json.loads(request.get_data().decode("utf-8"),
                             object_pairs_hook=reject_duplicate_keys,
                             parse_constant=reject_nonfinite)
    except (ValueError, UnicodeError, RecursionError):
        raise ApiError(400, "invalid_json", "请求体必须为有效的 UTF-8 JSON")
    if not isinstance(payload, dict):
        g.push_parsed_json = payload
        g.push_json_source = "plaintext"
        raise ApiError(400, "invalid_payload", "JSON 顶层必须是对象")
    g.encrypted = isinstance(payload.get("data"), str)
    if not g.encrypted:
        g.push_parsed_json = payload
        g.push_json_source = "plaintext"
    if g.encrypted:
        if set(payload) != {"data"}:
            raise ApiError(400, "invalid_encrypted_payload", "加密请求外层只能包含 data 字符串")
        payload = decrypt_payload(payload["data"], config_dir)
        g.push_parsed_json = payload
        g.push_json_source = "decrypted"
        if not isinstance(payload, dict):
            raise ApiError(400, "invalid_payload", "解密后的 JSON 顶层必须是对象")
    if set(payload) - {"request_id", "event", "sent_at", "data"}:
        raise ApiError(400, "unknown_field", "业务字段请放在 data 对象中")
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID_PATTERN.fullmatch(request_id):
        raise ApiError(400, "invalid_request_id", "request_id 必须为 1-128 位字母、数字或 _.:-")
    event = payload.get("event", "message")
    if not isinstance(event, str) or not EVENT_PATTERN.fullmatch(event):
        raise ApiError(400, "invalid_event", "event 必须为 1-64 位字母、数字或 _.:-")
    if not isinstance(payload.get("data"), dict):
        raise ApiError(400, "invalid_data", "data 必须是 JSON 对象")
    if "sent_at" in payload:
        try:
            if not isinstance(payload["sent_at"], str) or len(payload["sent_at"]) > 64:
                raise ValueError()
            parsed_time = datetime.fromisoformat(payload["sent_at"].replace("Z", "+00:00"))
            if parsed_time.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise ApiError(400, "invalid_sent_at", "sent_at 必须是带时区的 ISO 8601 时间")
    payload["event"] = event
    try:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
        canonical.encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        raise ApiError(400, "invalid_json", "JSON 包含无法保存的字符或数值")
    return payload, canonical
