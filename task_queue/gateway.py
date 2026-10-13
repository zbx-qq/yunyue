"""同一隧道入口按路径分流；业务鉴权、解密和字段规则仍由各服务处理。"""
import argparse
from pathlib import Path
from shared.paths import PROJECT_ROOT
from shared.webhook_access import DEFAULT_CONFIG_DIR, MAX_BODY_BYTES, read_access_files
from task_queue.webhook import create_app as create_approval_app, setup_logging
from billing.server import create_app as create_billing_app


class Gateway:
    def __init__(self, approval, billing):
        self.approval, self.billing = approval, billing

    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        if path == '/billing/health':
            environ = dict(environ, PATH_INFO='/health')
            return self.billing(environ, start_response)
        if any(path == route or path.startswith(route + '/')
               for route in ('/api/bind-card', '/api/card-check')):
            return self.billing(environ, start_response)
        return self.approval(environ, start_response)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=80)
    parser.add_argument('--config-dir', type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument('--approval-database', type=Path, required=True)
    parser.add_argument('--binding-database', type=Path, required=True)
    parser.add_argument('--check-database', type=Path, required=True)
    parser.add_argument('--approval-upstream', help='Loopback SSH relay URL for a remote invitation service')
    args = parser.parse_args(argv)
    read_access_files(args.config_dir)
    setup_logging(PROJECT_ROOT / 'logs/gateway-approval.log')
    if args.approval_upstream:
        from task_queue.remote_approval import RemoteApproval
        approval = RemoteApproval(args.approval_upstream)
    else:
        approval = create_approval_app(args.config_dir, args.approval_database)
    app = Gateway(approval,
                  create_billing_app(args.config_dir, args.binding_database, args.check_database))
    from waitress import serve
    serve(app, host='127.0.0.1', port=args.port, threads=8,
          max_request_body_size=MAX_BODY_BYTES, max_request_header_size=16384,
          channel_timeout=30, connection_limit=100, clear_untrusted_proxy_headers=False)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
