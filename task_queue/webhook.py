"""接收、解密并持久化推送消息及审批队列；浏览器操作由独立消费者执行。"""
from shared.paths import PROJECT_ROOT
from shared.webhook_access import (ApiError, DEFAULT_CONFIG_DIR, MAX_BODY_BYTES,
    read_access_files, visitor_ip, decrypt_payload, parse_payload)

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

from task_queue.store import (DEFAULT_DB, TaskConflict, TaskValidationError,
                            enqueue_tasks, extract_tasks, import_legacy_results, initialize_queue)

PROJECT_DIR = PROJECT_ROOT
SHANGHAI = timezone(timedelta(hours=8))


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
    parser.add_argument("--db-file", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    logger = setup_logging(PROJECT_DIR / "logs" / "webhook.log")
    app = create_app(args.config_dir, args.db_file)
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
