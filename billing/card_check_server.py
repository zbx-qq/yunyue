"""第三种独立接口：按尾号设置默认卡，关闭提示并核查最终 Default 标记。"""

import argparse
import hmac
import json
import logging
import sqlite3
import threading
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask, g, jsonify, request
from werkzeug.exceptions import HTTPException
from shared.environment_lock import call_in_environment

from shared.webhook_access import (ApiError, DEFAULT_CONFIG_DIR, MAX_BODY_BYTES,
                            parse_payload, read_access_files, visitor_ip)
from billing.card_check import (CardCheckReview, CardCheckValidation, CardMenuReview, CardDefaultReview,
                                check_in_environment, check_parameters)
import billing.card_check_queue as queue


LOGGER = logging.getLogger('billing_card_check')


class EnvironmentBusy(CardCheckReview):
    pass


def guard_environment(environment_id, approval_database=queue.APPROVAL_DB):
    """只读核查审批环境占用；占用时任务延后，不连接该浏览器。"""
    if not Path(approval_database).is_file():
        raise CardCheckReview('无法核查审批环境占用')
    try:
        with closing(sqlite3.connect(Path(approval_database).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            for row in db.execute("SELECT payload FROM approval_tasks WHERE status IN ('pending','processing')"):
                task = json.loads(row[0])
                environments = task.get('environment_ids', [task.get('environment_id')])
                if not isinstance(environments, list):
                    raise ValueError()
                if environment_id in environments:
                    raise EnvironmentBusy('该环境正在等待或执行审批')
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        raise CardCheckReview('审批环境占用核查失败') from None


def run_one(database, checker=check_in_environment, guard=guard_environment):
    """按推送顺序读环境，匹配即停止；读取异常和未匹配是不同结果。"""
    task = queue.claim(database)
    if task is None:
        return False
    parameters = task['parameters']
    uncertain = busy = False
    menu_attempted = False
    default_attempted = False
    confirmation_attempted = False
    done_attempted = False
    result = None

    def record_menu_attempt():
        nonlocal menu_attempted
        queue.mark_menu_attempt(database, task['receipt_id'])
        menu_attempted = True

    def record_default_attempt():
        nonlocal default_attempted
        queue.mark_default_attempt(database, task['receipt_id'])
        default_attempted = True

    def record_confirmation_attempt():
        nonlocal confirmation_attempted
        queue.mark_confirmation_attempt(database, task['receipt_id'])
        confirmation_attempted = True

    def record_done_attempt():
        nonlocal done_attempted
        queue.mark_done_attempt(database, task['receipt_id'])
        done_attempted = True

    def interrupted_result(environment, menu_flag=False, default_flag=False, confirmation_flag=False, done_flag=False):
        return dict(status='needs_review', matched=True, environment_id=environment,
                    menu_click_attempted=menu_attempted or menu_flag, menu_opened=False,
                    default_click_attempted=default_attempted or default_flag,
                    confirmation_click_attempted=confirmation_attempted or confirmation_flag,
                    default_success_ready=False, done_clicked=False,
                    done_click_attempted=done_attempted or done_flag, success_closed=False,
                    confirmation_ready=False, default_confirmed=False,
                    reason='default_done_unconfirmed' if done_attempted or done_flag else
                    'default_confirmation_unconfirmed' if confirmation_attempted or confirmation_flag else
                    'default_menu_unconfirmed' if default_attempted or default_flag else 'card_menu_unconfirmed')

    for environment in parameters['environment_ids']:
        try:
            current = call_in_environment(checker, environment, parameters, guard, busy_error=EnvironmentBusy,
                              before_menu_click=record_menu_attempt, before_default_click=record_default_attempt,
                              before_confirmation_click=record_confirmation_attempt, before_done_click=record_done_attempt)
            if current.get('status') not in ('matched', 'menu_opened', 'default_confirmation_ready', 'default_success_ready', 'default_done_closed', 'default_verified', 'not_matched') \
                    or current.get('matched') is not (current['status'] != 'not_matched'):
                raise CardCheckReview('环境核对结果不明确')
            if current['status'] == 'default_confirmation_ready' and (current.get('confirmation_ready') is not True
                    or current.get('default_confirmed') is not False):
                raise CardCheckReview('默认卡确认弹窗的阶段结果不明确')
            if current['status'] == 'default_success_ready' and (not confirmation_attempted
                    or current.get('confirmation_clicked') is not True or current.get('default_success_ready') is not True
                    or current.get('done_clicked') is not False or current.get('default_confirmed') is not False):
                raise CardCheckReview('默认卡成功提示的阶段结果不明确')
            if current['status'] == 'default_done_closed' and (not done_attempted
                    or current.get('done_clicked') is not True or current.get('success_closed') is not True
                    or current.get('default_confirmed') is not False):
                raise CardCheckReview('Done 关闭弹窗的阶段结果不明确')
            if current['status'] == 'default_verified':
                if not done_attempted or current.get('done_clicked') is not True or current.get('success_closed') is not True:
                    raise CardCheckReview('最终核查前的 Done 状态不明确')
                if current.get('default_confirmed') is not True or current.get('target_is_default') is not True \
                        or current.get('matching_card_count') != 1 or current.get('default_count') != 1 \
                        or current.get('other_default_count') != 0:
                    raise CardDefaultReview('最终默认卡核查结果不明确')
            if current['matched']:
                result = dict(current, environment_id=environment)
                break
        except CardDefaultReview:
            result = dict(status='needs_review', matched=True, environment_id=environment,
                          menu_click_attempted=True, default_click_attempted=True, confirmation_click_attempted=True,
                          done_click_attempted=True, done_clicked=True, success_closed=True, default_confirmed=False,
                          reason='default_state_unconfirmed')
            break
        except CardMenuReview as exc:
            result = interrupted_result(environment, exc.click_attempted, exc.default_click_attempted,
                                        exc.confirmation_click_attempted, exc.done_click_attempted)
            break
        except EnvironmentBusy:
            if menu_attempted:
                result = interrupted_result(environment)
                break
            busy = True
        except Exception:
            # 不记录异常原文、完整推送、控制通道地址或卡片输入值。
            if menu_attempted:
                result = interrupted_result(environment)
                break
            uncertain = True
    if result is None and busy:
        queue.defer(database, task['receipt_id'])
        LOGGER.info('核对任务延后：审批环境占用')
        return True
    if result is None:
        result = dict(status='needs_review' if uncertain else 'not_matched',
                      matched=None if uncertain else False, matching_card_count=0,
                      reason='page_or_environment_unconfirmed' if uncertain else 'card_tail_not_found')
    queue.finish(database, task['receipt_id'], result)
    LOGGER.info('核对任务完成 status=%s', result['status'])
    return True


def consume(database, stop):
    while not stop.is_set():
        try:
            if not run_one(database):
                stop.wait(1)
        except Exception:
            LOGGER.error('第三种消费者内部异常，停止服务；已记录菜单点击的任务将保留待核查')
            # 不能继续接受任务却留下失效的消费者。
            import os
            os._exit(1)


def create_app(config_dir=None, database=None):
    config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
    database = Path(database or queue.DEFAULT_DB)
    queue.initialize(database)
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = MAX_BODY_BYTES
    app.json.ensure_ascii = False

    @app.before_request
    def authorize():
        _, token, networks, hostname, enabled = read_access_files(config_dir)
        if request.host.lower() != hostname:
            raise ApiError(403, 'host_not_allowed', '请通过配置的公网域名访问')
        address = visitor_ip()
        if enabled and not any(address in network for network in networks):
            raise ApiError(403, 'ip_not_allowed', '来源 IP 不在访问白名单内')
        prefix, separator, supplied = request.headers.get('Authorization', '').partition(' ')
        if prefix.lower() != 'bearer' or not separator \
                or not hmac.compare_digest(supplied.encode('utf-8'), token.encode('ascii')):
            raise ApiError(401, 'unauthorized', '调用密钥缺失或无效')

    @app.after_request
    def safe_response(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        LOGGER.info('接口响应 method=%s status=%s', request.method, response.status_code)
        return response

    @app.errorhandler(ApiError)
    def api_error(exc):
        response = jsonify(success=False, code=exc.code, message=exc.message, msg=exc.message)
        if exc.status == 401:
            response.headers['WWW-Authenticate'] = 'Bearer'
        return response, exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return jsonify(success=False, code='http_error', message='接口或请求格式无效'), exc.code

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        LOGGER.error('尾号核对接口内部异常')
        return jsonify(success=False, code='internal_error', message='核对任务保存或读取失败'), 500

    @app.post('/api/card-check')
    def push():
        # 复用原有 AES-GCM 封装及 JSON 校验，不调用原审批应用的完整 JSON 日志钩子。
        payload, _ = parse_payload(config_dir)
        if not g.encrypted:
            raise ApiError(400, 'encryption_required', '核对推送须使用 AES-GCM 加密封装')
        try:
            parameters = check_parameters(payload['data'])
        except CardCheckValidation as exc:
            raise ApiError(400, 'invalid_card_check', str(exc)) from None
        try:
            result = queue.enqueue(database, payload['request_id'], parameters)
        except queue.CheckConflict:
            raise ApiError(409, 'request_id_conflict', 'request_id 已用于其他核对数据') from None
        return jsonify(success=True, code='accepted', message='已入队；accepted 不表示核对通过',
                       result_url='/api/card-check/' + result['receipt_id'], **result), 202

    @app.get('/api/card-check/<uuid:receipt>')
    def result(receipt):
        saved = queue.get_result(database, str(receipt))
        if saved is None:
            raise ApiError(404, 'not_found', '核对任务不存在')
        return jsonify(success=True, code='check_result', **saved)

    @app.get('/health')
    def health():
        with queue.connection(database) as db:
            db.execute('SELECT 1 FROM card_checks LIMIT 1')
        return jsonify(success=True, code='healthy')

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8001)
    parser.add_argument('--config-dir', type=Path, default=DEFAULT_CONFIG_DIR)
    parser.add_argument('--database', type=Path, default=queue.DEFAULT_DB)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('port 无效')
    target = queue.PROJECT / 'logs' / 'billing-card-check.log'
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(target, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(message)s'))
    LOGGER.setLevel(logging.INFO)
    LOGGER.addHandler(handler)
    LOGGER.propagate = False
    stop = threading.Event()
    try:
        read_access_files(args.config_dir)
        app = create_app(args.config_dir, args.database)
        with queue.consumer_lock(args.database):
            queue.recover_reads(args.database)
            # 先绑定监听端口；端口冲突时不启动消费者，避免后台误执行任务。
            from waitress import create_server
            server = create_server(app, host='127.0.0.1', port=args.port, threads=8,
                                   max_request_body_size=MAX_BODY_BYTES, max_request_header_size=16384,
                                   channel_timeout=30, connection_limit=100,
                                   clear_untrusted_proxy_headers=False)
            worker = threading.Thread(target=consume, args=(args.database, stop), daemon=True)
            worker.start()
            print(f'尾号核对独立接口已启动：127.0.0.1:{args.port}/api/card-check；日志：{target}', flush=True)
            try:
                server.run()
            finally:
                stop.set()
                server.close()
                worker.join()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        print('尾号核对服务未启动或已停止，请检查独立日志、配置或端口占用。', flush=True)
        LOGGER.error('服务启动或运行失败，未输出配置和异常原文')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
