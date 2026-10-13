"""持久回传已完成结果；重试仅操作 outbox，不重复浏览器业务。"""
import json
import logging
import os
import time
import uuid
from pathlib import Path

import requests

from billing.card_check_queue import connection

CALLBACK_URL = 'https://business.wewallmedia.com/api/cards/bind_callback'
LOGGER = logging.getLogger('billing_service')
LEASE_SECONDS = 300


def load_config(path):
    config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if config.get('url') != CALLBACK_URL or config.get('method') != 'POST':
        raise ValueError('回传地址或方法未配置')
    if config.get('auth_mode') != 'report_dpapi':
        raise ValueError('回传鉴权方式未配置')
    codes = config.get('response_success_codes')
    if not isinstance(codes, list) or not codes or any(
            isinstance(code, bool) or not isinstance(code, (str, int)) for code in codes):
        raise ValueError('回传成功响应未配置')
    if not isinstance(config.get('send_failures'), bool):
        raise ValueError('回传结果范围未配置')
    return config


def configured_headers(config):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if config['auth_mode'] == 'report_dpapi':
        from billing.test_secrets import _crypt
        path = Path(os.environ['LOCALAPPDATA']) / 'Yunyue/deployment/report.dpapi'
        values = json.loads(_crypt(path.read_bytes(), decrypt=True))
        if not isinstance(values.get('X_ACCESS_KEY'), str) or not values['X_ACCESS_KEY']:
            raise ValueError('回传认证不可用')
        headers['X-Access-Key'] = values['X_ACCESS_KEY']
        if values.get('ACCESS_TOKEN'):
            headers['Authorization'] = values['ACCESS_TOKEN']
    return headers


def claim(database, send_failures, now=None):
    now = time.time() if now is None else now
    token = str(uuid.uuid4())
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM billing_result_outbox WHERE "
            "((status IN ('awaiting_endpoint','retry') AND next_attempt_at<=?) "
            "OR (status='sending' AND locked_until<=?)) "
            "AND (? OR json_extract(payload,'$.code')=200) "
            'ORDER BY created_at,receipt_id LIMIT 1', (now, now, send_failures)).fetchone()
        if row is None:
            return None
        db.execute("UPDATE billing_result_outbox SET status='sending',claim_token=?,locked_until=?, "
                   'attempts=attempts+1 WHERE receipt_id=?',
                   (token, now + LEASE_SECONDS, row['receipt_id']))
        return dict(receipt_id=row['receipt_id'], payload=json.loads(row['payload']),
                    claim_token=token, attempts=row['attempts'] + 1)


def complete(database, item, error=None, now=None):
    now = time.time() if now is None else now
    with connection(database) as db:
        if error is None:
            changed = db.execute("UPDATE billing_result_outbox SET status='delivered',delivered_at=?, "
                "locked_until=0,claim_token=NULL,last_error=NULL WHERE receipt_id=? "
                "AND status='sending' AND claim_token=?", (now, item['receipt_id'], item['claim_token'])).rowcount
        else:
            delay = min(3600, 30 * 2 ** min(item['attempts'] - 1, 7))
            changed = db.execute("UPDATE billing_result_outbox SET status='retry',next_attempt_at=?, "
                "locked_until=0,claim_token=NULL,last_error=? WHERE receipt_id=? "
                "AND status='sending' AND claim_token=?",
                (now + delay, error, item['receipt_id'], item['claim_token'])).rowcount
        return changed == 1


def response_accepted(response, config):
    if not 200 <= response.status_code < 300:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    if not isinstance(payload, dict) or payload.get('success') is False:
        return False
    return str(payload.get('code')) in {str(code) for code in config['response_success_codes']}


def deliver_one(database, config, headers, post=None):
    item = claim(database, config['send_failures'])
    if item is None:
        return False
    post = post or requests.post
    try:
        response = post(config['url'], json=item['payload'],
            headers=dict(headers, **{'Idempotency-Key': item['receipt_id']}),
            timeout=(10, 30), allow_redirects=False)
        error = None if response_accepted(response, config) else 'callback_response_unconfirmed'
        if not 200 <= response.status_code < 300:
            error = 'callback_http_' + str(int(response.status_code))
    except Exception:
        # 不记录第三方响应体、认证值、请求载荷或异常原文。
        error = 'callback_transport_failed'
    if complete(database, item, error):
        LOGGER.info('业务结果回传 status=%s', 'delivered' if error is None else 'retry')
    return True


def delivery_loop(databases, config_path, stop):
    warned = False
    while not stop.is_set():
        try:
            config = load_config(config_path)
            headers = configured_headers(config)
            warned = False
            worked = False
            for database in databases:
                if stop.is_set():
                    break
                worked = deliver_one(database, config, headers) or worked
            stop.wait(0.1 if worked else 1)
        except Exception:
            if not warned:
                LOGGER.error('业务回传暂不可用，结果保留等待恢复；配置与异常原文未输出')
                warned = True
            stop.wait(5)
