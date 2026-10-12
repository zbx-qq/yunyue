"""为 Cloudflare 已配置的本机 80 端口提供同一推送接口。"""

import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from webhook_server import DEFAULT_CONFIG_DIR, MAX_BODY_BYTES, create_app, read_access_files, setup_logging
from waitress import serve


if __name__ == "__main__":
    read_access_files(DEFAULT_CONFIG_DIR)
    logger = setup_logging(PROJECT_DIR / "logs" / "webhook-cloudflare.log")
    app = create_app(DEFAULT_CONFIG_DIR)
    logger.info("启动 Cloudflare 接收入口 http://127.0.0.1:80")
    serve(app, host="127.0.0.1", port=80, threads=8,
          max_request_body_size=MAX_BODY_BYTES, max_request_header_size=16384,
          channel_timeout=30, connection_limit=100,
          clear_untrusted_proxy_headers=False)
