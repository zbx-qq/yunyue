"""接收、解密并持久化推送消息及审批队列；浏览器操作由独立消费者执行。"""

import argparse
import base64
import binascii
import hmac
import ipaddress
import json
import logging
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import Flask, g, jsonify, request
from werkzeug.exceptions import HTTPException

from approval_queue import (DEFAULT_DB, TaskConflict, TaskValidationError,
                            enqueue_tasks, extract_tasks, import_legacy_results, initialize_queue)

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_DIR = Path.home() / "Desktop" / "Webhook接口配置"
MAX_BODY_BYTES = 1024 * 1024
SHANGHAI = timezone(timedelta(hours=8))
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
EVENT_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")


class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def setup_logging(log_file):
    log_file = Path(log_file)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("webhook")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        formatter = logging.Formatter(
            "%(asctime)s +08:00 | %(levelname)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        formatter.converter = lambda timestamp: time.gmtime(timestamp + 8 * 3600)
        for handler in (
            logging.StreamHandler(),
            RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024,
                                backupCount=5, encoding="utf-8"),
        ):
            handler.setFormatter(formatter)
            logger.addHandler(handler)
    return logger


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


@contextmanager
def database_connection(db_file):
    connection = sqlite3.connect(db_file, timeout=10)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database(db_file):
    db_file.parent.mkdir(parents=True, exist_ok=True)
    with database_connection(db_file) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                receipt_id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL UNIQUE,
                payload TEXT NOT NULL,
                sender_ip TEXT NOT NULL,
                received_at TEXT NOT NULL
            )
        """)
        initialize_queue(connection)
    if Path(db_file).resolve() == DEFAULT_DB.resolve():
        import_legacy_results(db_file, PROJECT_DIR / "work" / "approval_results.json")


def save_message(db_file, payload, canonical, sender_ip, tasks=()):
    receipt_id = str(uuid.uuid4())
    received_at = datetime.now(SHANGHAI).isoformat(timespec="milliseconds")
    with database_connection(db_file) as connection:
        connection.execute("PRAGMA synchronous=FULL")
        try:
            connection.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
                (receipt_id, payload["request_id"], canonical, sender_ip, received_at),
            )
            duplicate = False
        except sqlite3.IntegrityError:
            row = connection.execute(
                "SELECT receipt_id, payload, received_at FROM messages WHERE request_id = ?",
                (payload["request_id"],),
            ).fetchone()
            if row is None:
                raise
            if row[1] != canonical:
                raise ApiError(409, "request_id_conflict", "该 request_id 已用于不同内容")
            receipt_id, received_at, duplicate = row[0], row[2], True
        queued = 0 if duplicate else enqueue_tasks(connection, payload["request_id"], tasks)
    return dict(request_id=payload["request_id"], receipt_id=receipt_id,
                received_at=received_at, duplicate=duplicate,
                task_count=len(tasks), queued_count=queued,
                duplicate_task_count=len(tasks) - queued,
                task_ids=[task["id"] for task in tasks])


def queue_is_enabled(config_dir):
    try:
        settings = json.loads((config_dir / "服务配置.json").read_text(encoding="utf-8-sig"))
        enabled = settings.get("approval_queue_enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("approval_queue_enabled 必须为布尔值")
        return enabled
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ApiError(503, "access_config_error", "审批队列配置不可用") from exc


def create_app(config_dir=None, db_file=None):
    config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
    db_file = Path(db_file or PROJECT_DIR / "work" / "webhook" / "messages.sqlite3")
    initialize_database(db_file)
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=MAX_BODY_BYTES, DB_FILE=db_file,
                      CONFIG_DIR=config_dir)
    app.json.ensure_ascii = False
    logger = logging.getLogger("webhook")

    @app.before_request
    def capture_push_body():
        if request.path == "/api/push" and request.method == "POST":
            g.push_trace_id = uuid.uuid4().hex
            g.push_body_state = "unavailable"
            try:
                raw = request.get_data(cache=True)
            except HTTPException:
                g.push_body_state = "body_read_rejected"
                raise
            try:
                g.push_body_raw = raw.decode("utf-8")
                g.push_body_encoding = "utf-8"
            except UnicodeError:
                g.push_body_raw = base64.b64encode(raw).decode("ascii")
                g.push_body_encoding = "base64"
            g.push_body_state = "captured"

    @app.before_request
    def authorize():
        _, token, networks, hostname, whitelist_enabled = read_access_files(config_dir)
        if request.host.lower() != hostname:
            raise ApiError(403, "host_not_allowed", "请通过配置的公网域名访问")
        address = visitor_ip()
        g.sender_ip = str(address)
        if whitelist_enabled and not any(address in network for network in networks):
            raise ApiError(403, "ip_not_allowed", "来源 IP 不在访问白名单内")
        header = request.headers.get("Authorization", "")
        prefix, separator, supplied = header.partition(" ")
        if (prefix.lower() != "bearer" or not separator or
                not hmac.compare_digest(supplied.encode("utf-8"), token.encode("ascii"))):
            raise ApiError(401, "unauthorized", "调用密钥缺失或无效")

    @app.after_request
    def response_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        error = getattr(g, "response_error", None)
        if error:
            # 错误说明与完整推送 JSON 分别记录，不记录认证头或本机密钥。
            logger.info("ip=%s method=%s status=%s code=%s message=%s",
                        getattr(g, "sender_ip", "unknown"), request.method, response.status_code,
                        error[0], json.dumps(error[1], ensure_ascii=False))
        else:
            logger.info("ip=%s method=%s status=%s", getattr(g, "sender_ip", "unknown"),
                        request.method, response.status_code)
        if hasattr(g, "push_trace_id"):
            audit = {
                "trace_id": g.push_trace_id,
                "ip": getattr(g, "sender_ip", "unknown"),
                "status": response.status_code,
                "code": error[0] if error else "accepted" if response.status_code == 200 else "http_error",
                "message": error[1] if error else "已接收并保存" if response.status_code == 200 else "",
                "body_state": g.push_body_state,
                "body_encoding": getattr(g, "push_body_encoding", None),
                "body_raw": getattr(g, "push_body_raw", None),
                "json_source": getattr(g, "push_json_source", "unavailable"),
                "payload_json": getattr(g, "push_parsed_json", None),
            }
            # 一条完整 JSON 对应一次推送；转义换行，避免连续推送的多行内容交错。
            audit_json = json.dumps(audit, ensure_ascii=False, separators=(",", ":"))
            # 非法 Unicode 转义可能导致日志文件写入失败，保留为 JSON 转义。
            audit_json = audit_json.encode("utf-8", errors="backslashreplace").decode("utf-8")
            logger.info("push_json=%s", audit_json)
        return response

    @app.errorhandler(ApiError)
    def api_error(exc):
        g.response_error = (exc.code, exc.message)
        if exc.status == 503:
            logger.error("访问配置读取失败", exc_info=True)
        response = jsonify(success=False, code=exc.code, message=exc.message)
        if exc.status == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
        return response, exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        descriptions = {400: ("bad_request", "请求格式错误"),
                        404: ("not_found", "接口不存在"),
                        405: ("method_not_allowed", "请求方法不支持"),
                        413: ("payload_too_large", "请求体不能超过 1 MiB")}
        code, message = descriptions.get(exc.code, ("http_error", "HTTP 请求错误"))
        g.response_error = (code, message)
        response = jsonify(success=False, code=code, message=message)
        if exc.code == 405:
            response.headers["Allow"] = ", ".join(exc.valid_methods or [])
        return response, exc.code

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        g.response_error = ("internal_error", "保存失败，请稍后重试")
        logger.exception("推送接口内部错误")
        return jsonify(success=False, code="internal_error", message="保存失败，请稍后重试"), 500

    @app.post("/api/push")
    def push():
        payload, canonical = parse_payload(config_dir)
        try:
            tasks = extract_tasks(payload) if queue_is_enabled(config_dir) else []
        except TaskValidationError as exc:
            raise ApiError(400, "invalid_task", str(exc)) from exc
        try:
            result = save_message(db_file, payload, canonical, g.sender_ip, tasks)
        except TaskConflict as exc:
            raise ApiError(409, "task_id_conflict", str(exc)) from exc
        logger.info("request_id=%s receipt_id=%s duplicate=%s encrypted=%s queued=%s",
                    result["request_id"], result["receipt_id"], result["duplicate"], g.encrypted, result["queued_count"])
        return jsonify(success=True, code="accepted", message="已接收并保存", **result)

    @app.get("/health")
    def health():
        # 白名单与密钥同样保护健康检查，不返回配置、密钥或消息。
        with database_connection(db_file) as connection:
            connection.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
        return jsonify(success=True, code="healthy", message="服务正常")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
    args = parser.parse_args()
    logger = setup_logging(PROJECT_DIR / "logs" / "webhook.log")
    app = create_app(args.config_dir)
    # 启动前校验配置；空白名单是合法的拒绝所有来源配置。
    provider, _, networks, _, whitelist_enabled = read_access_files(args.config_dir)
    logger.info("启动 POST 接口 http://127.0.0.1:%s/api/push provider=%s ip_whitelist_enabled=%s whitelist_entries=%s",
                args.port, provider, whitelist_enabled, len(networks))
    from waitress import serve
    serve(app, host="127.0.0.1", port=args.port, threads=8,
          max_request_body_size=MAX_BODY_BYTES, max_request_header_size=16384,
          channel_timeout=30, connection_limit=100,
          clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()
