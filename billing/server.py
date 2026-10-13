"""两个业务接口共用 HTTP 服务和单消费者；不启动原审批服务。"""
import argparse
import json
import logging
import threading
from functools import partial
from pathlib import Path
from logging.handlers import RotatingFileHandler

from flask import g, jsonify
from shared.paths import PROJECT_ROOT
from shared.environment_lock import call_in_environment
from shared.webhook_access import ApiError, DEFAULT_CONFIG_DIR, MAX_BODY_BYTES, parse_payload, read_access_files
from billing.card_check_server import (create_app as create_check_app, run_one as run_check_one,
                                      guard_environment, EnvironmentBusy)
from billing import card_check_queue as checks
from billing import binding_queue as bindings
from billing.binding_payload import binding_parameters
from billing.executor import execute_in_environment, PreflightError

LOGGER = logging.getLogger('billing_service')


def run_binding_one(database, vault, checker=execute_in_environment, guard=guard_environment):
    task = bindings.claim(database)
    if task is None:
        return False
    receipt = task['receipt_id']
    stage = 'claimed'
    def checkpoint(value):
        nonlocal stage
        bindings.checkpoint(database, receipt, value)
        stage = value
    try:
        parameters = json.loads(vault.open(task['payload'], receipt))
        busy = False
        result = None
        for environment in parameters['environment_ids']:
            try:
                current = call_in_environment(checker, environment, parameters, guard, checkpoint,
                                              busy_error=EnvironmentBusy)
                if current.get('status') == 'binding_verified' and current.get('card_verified') is True \
                        and ((current.get('flow') == 'first' and stage == 'verify_card'
                              and current.get('default_confirmed') is False)
                             or (current.get('flow') == 'second' and stage == 'set_default'
                                 and current.get('default_confirmed') is True)):
                    result = current
                else:
                    result = dict(status='needs_review', reason='workflow_unconfirmed')
                    if current.get('flow') in ('first', 'second'):
                        result['flow'] = current['flow']
                break
            except EnvironmentBusy:
                if stage not in ('claimed', 'connecting'):
                    raise
                busy = True
            except PreflightError:
                if stage not in ('claimed', 'connecting'):
                    raise
        if result is None and busy:
            bindings.defer(database, receipt)
            return True
        if result is None:
            result = dict(status='failed', reason='environments_unavailable')
    except Exception:
        result = dict(status='needs_review', reason='execution_unconfirmed')
    bindings.finish(database, receipt, result)
    LOGGER.info('绑卡任务结束 status=%s', result['status'])
    return True


def create_app(config_dir=None, binding_database=None, check_database=None):
    config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
    binding_database = Path(binding_database or bindings.DEFAULT_DB)
    check_database = Path(check_database or checks.DEFAULT_DB)
    if binding_database.resolve() == check_database.resolve():
        raise ValueError('两个业务数据库不能相同')
    vault = bindings.initialize(binding_database)
    app = create_check_app(config_dir, check_database)
    app.extensions['billing_vault'] = vault

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        LOGGER.error('绑卡业务接口内部异常，未输出异常原文')
        return jsonify(success=False, code='internal_error', message='业务任务保存或读取失败'), 500

    @app.post('/api/bind-card')
    def bind_push():
        payload, _ = parse_payload(config_dir)
        if not g.encrypted:
            raise ApiError(400, 'encryption_required', '绑卡推送须使用 AES-GCM 加密封装')
        try:
            parameters = binding_parameters(payload['data'])
        except ValueError as exc:
            raise ApiError(400, 'invalid_binding', str(exc)) from None
        try:
            saved = bindings.enqueue(binding_database, vault, payload['request_id'], parameters)
        except bindings.BindingConflict:
            raise ApiError(409, 'request_id_conflict', 'request_id 已用于其他绑卡数据') from None
        return jsonify(success=True, code='accepted', message='已入队；accepted 不表示绑卡成功',
                       result_url='/api/bind-card/' + saved['receipt_id'], **saved), 202

    @app.get('/api/bind-card/<uuid:receipt>')
    def bind_result(receipt):
        saved = bindings.get_result(binding_database, str(receipt))
        if saved is None:
            raise ApiError(404, 'not_found', '绑卡任务不存在')
        return jsonify(success=True, code='binding_result', **saved)

    def health():
        with bindings.connection(binding_database) as db:
            db.execute('SELECT 1 FROM bindings LIMIT 1')
        with checks.connection(check_database) as db:
            db.execute('SELECT 1 FROM card_checks LIMIT 1')
        return jsonify(success=True, code='healthy')
    app.view_functions['health'] = health
    return app


def consume(binding_database, check_database, vault, stop, guard=guard_environment):
    while not stop.is_set():
        try:
            worked = run_binding_one(binding_database, vault, guard=guard)
            worked = run_check_one(check_database, guard=guard) or worked
            if not worked:
                stop.wait(1)
        except Exception:
            LOGGER.error('消费者内部异常，停止服务；已开始的任务保留待核查')
            import os
            os._exit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8002)
    parser.add_argument('--config-dir', type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument('--binding-database', type=Path, default=bindings.DEFAULT_DB)
    parser.add_argument('--check-database', type=Path, default=checks.DEFAULT_DB)
    parser.add_argument('--callback-config', type=Path,
                        help='已确认的主动回传协议配置，未提供时仅保存结果')
    parser.add_argument('--approval-database', type=Path, default=checks.APPROVAL_DB,
                        help='仅用于只读占用检查；不复制或迁移审批任务')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('port 无效')
    target = PROJECT_ROOT / 'logs/billing-service.log'
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(target, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(message)s'))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    check_logger = logging.getLogger('billing_card_check')
    check_logger.addHandler(handler)
    check_logger.setLevel(logging.INFO)
    check_logger.propagate = False
    stop = threading.Event()
    try:
        read_access_files(args.config_dir)
        # 同时持有两个消费者锁，阻止旧尾号消费者和新服务重复处理默认卡任务。
        with bindings.consumer_lock(args.binding_database), checks.consumer_lock(args.check_database):
            app = create_app(args.config_dir, args.binding_database, args.check_database)
            from waitress import create_server
            server = create_server(app, host='127.0.0.1', port=args.port, threads=8,
                                   max_request_body_size=MAX_BODY_BYTES, max_request_header_size=16384,
                                   channel_timeout=30, connection_limit=100, clear_untrusted_proxy_headers=False)
            try:
                bindings.recover(args.binding_database)
                checks.recover_reads(args.check_database)
                worker = threading.Thread(target=consume, args=(args.binding_database, args.check_database,
                                          app.extensions['billing_vault'], stop,
                                          partial(guard_environment, approval_database=args.approval_database)), daemon=True)
                worker.start()
                reporter = None
                if args.callback_config is not None:
                    from billing.callback_delivery import delivery_loop
                    reporter = threading.Thread(target=delivery_loop, args=(
                        (args.binding_database, args.check_database), args.callback_config, stop), daemon=True)
                    reporter.start()
                try:
                    server.run()
                finally:
                    stop.set()
                    worker.join()
                    if reporter is not None:
                        reporter.join()
            finally:
                server.close()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        LOGGER.error('绑卡服务未启动或已停止；配置及异常原文未输出')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
