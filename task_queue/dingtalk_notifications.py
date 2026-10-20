"""独立钉钉异常通知：业务库只读，通知持久化及重试不调用业务执行器。"""
import argparse
import base64
import hashlib
import hmac
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests

from shared.environment_lock import environment_lock


SCHEMAS = {
    'account': ('account_tasks', 'task_id', 'task_id', 'state', '账号创建'),
    'invitation': ('approval_tasks', 'queue_id', 'task_id', 'status', '邀请审批'),
    'binding': ('bindings', 'receipt_id', 'receipt_id', 'status', '绑卡/换卡'),
    'card_check': ('card_checks', 'receipt_id', 'receipt_id', 'status', '默认卡/尾号核对'),
}
APP_ID = 1498762830
BEIJING = timezone(timedelta(hours=8))


class NotificationError(RuntimeError):
    pass


class DingTalk:
    def __init__(self, webhook, secret, *, post=None, clock=time.time):
        # 固定官方目的地，不把令牌发往配置中的其他主机或重定向地址。
        parsed = urlsplit(webhook)
        query = parse_qsl(parsed.query, keep_blank_values=True)
        if (parsed.scheme != 'https' or parsed.netloc != 'oapi.dingtalk.com'
                or parsed.path != '/robot/send' or parsed.fragment
                or len(query) != 1 or query[0][0] != 'access_token'
                or not re.fullmatch(r'[A-Za-z0-9_-]{8,256}', query[0][1])
                or not isinstance(secret, str) or not re.fullmatch(r'SEC[A-Za-z0-9]{8,256}', secret)):
            raise NotificationError('钉钉 Webhook 或加签密钥格式无效')
        self._token, self._secret = query[0][1], secret
        self._post, self.clock = post or requests.post, clock

    def send(self, content):
        timestamp = str(int(self.clock() * 1000))
        sign = base64.b64encode(hmac.new(
            self._secret.encode(), f'{timestamp}\n{self._secret}'.encode(), hashlib.sha256).digest()).decode()
        url = 'https://oapi.dingtalk.com/robot/send?' + urlencode({
            'access_token': self._token, 'timestamp': timestamp, 'sign': sign})
        try:
            response = self._post(url, json={'msgtype': 'text', 'text': {'content': content},
                                            'at': {'isAtAll': False}},
                                  timeout=(5, 10), allow_redirects=False)
            try:
                result = response.json() if response.status_code == 200 else None
                if (not isinstance(result, dict) or type(result.get('errcode')) is not int
                        or result['errcode'] != 0):
                    raise NotificationError('钉钉未确认通知送达')
            finally:
                response.close()
        except Exception:
            # requests 异常可能含完整 URL；禁止原样传播、记录响应正文或异常链。
            raise NotificationError('钉钉未确认通知送达，请检查网络、机器人及安全设置') from None


def sources_from_config(config):
    sources = config.get('sources')
    if not isinstance(sources, list) or not sources:
        raise NotificationError('至少配置一个本机业务数据源')
    identifiers, paths, validated = set(), set(), []
    state_path = Path(config['database']).resolve()
    for source in sources:
        identifier, kind = source.get('id'), source.get('kind')
        path = Path(source['database'])
        if (not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', identifier)
                or kind not in SCHEMAS or not path.is_absolute()
                or identifier in identifiers or path.resolve() in paths or path.resolve() == state_path):
            raise NotificationError('通知数据源必须使用唯一名称、支持的类型及独立绝对路径')
        identifiers.add(identifier)
        paths.add(path.resolve())
        validated.append({'id': identifier, 'kind': kind, 'database': path.resolve()})
    return validated


def read_source(source):
    table, identity, reference, status, _ = SCHEMAS[source['kind']]
    extra = ',reason' if source['kind'] == 'account' else ",'' AS reason"
    # mode=ro 防止路径拼错创建空业务库；query_only 再限制 SQL 写入。
    db = sqlite3.connect(source['database'].as_uri() + '?mode=ro', uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        return [dict(row) for row in db.execute(
            f'SELECT {identity} AS identity,{reference} AS reference,{status} AS state{extra} FROM {table}')]
    finally:
        db.close()


def signal_for(kind, row):
    if row['state'] in ('failed', 'not_matched'):
        return 'failed'
    if row['state'] in ('review', 'needs_review'):
        return 'review'
    if kind == 'account' and row['state'] == 'completed' and row['reason'] == 'completion_date_required':
        return 'completion_date_required'
    return ''


def safe_reference(kind, value):
    value = str(value)
    patterns = {'invitation': r'[0-9]{1,32}', 'account': r'account-[a-f0-9]{64}',
                'binding': r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}',
                'card_check': r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}'}
    return value if re.fullmatch(patterns[kind], value) else 'ref-' + hashlib.sha256(value.encode()).hexdigest()[:20]


class NotificationStore:
    def __init__(self, database, *, clock=time.time):
        self.database, self.clock = Path(database).resolve(), clock
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables:
                if db.execute('PRAGMA application_id').fetchone()[0] != APP_ID:
                    raise NotificationError('通知库路径已有其他数据库，禁止修改')
                if db.execute('PRAGMA user_version').fetchone()[0] != 1:
                    raise NotificationError('不支持的通知库版本')
            else:
                db.execute('CREATE TABLE sources (id TEXT PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL)')
                db.execute('''CREATE TABLE observations (source TEXT NOT NULL, task_key TEXT NOT NULL,
                            signal TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(source,task_key))''')
                db.execute('''CREATE TABLE events (id INTEGER PRIMARY KEY, source TEXT NOT NULL,
                            reference TEXT NOT NULL, signal TEXT NOT NULL, observed_at REAL NOT NULL,
                            attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
                            sent_at REAL)''')
                db.execute('CREATE TABLE throttle (id INTEGER PRIMARY KEY CHECK(id=1), next_at REAL NOT NULL)')
                db.execute('INSERT INTO throttle VALUES (1,0)')
                db.execute(f'PRAGMA application_id={APP_ID}')
                db.execute('PRAGMA user_version=1')

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def observe(self, source, rows, *, include_existing=False):
        now = self.clock()
        with self.transaction() as db:
            old_source = db.execute('SELECT * FROM sources WHERE id=?', (source['id'],)).fetchone()
            if old_source and (old_source['kind'], old_source['path']) != (source['kind'], str(source['database'])):
                raise NotificationError('通知数据源归属改变，请使用新名称')
            if not old_source:
                db.execute('INSERT INTO sources VALUES (?,?,?)',
                           (source['id'], source['kind'], str(source['database'])))
            for row in rows:
                key = hashlib.sha256(str(row['identity']).encode()).hexdigest()
                signal = signal_for(source['kind'], row)
                old = db.execute('SELECT * FROM observations WHERE source=? AND task_key=?',
                                 (source['id'], key)).fetchone()
                if old and old['signal'] == signal:
                    continue
                revision = old['revision'] + 1 if old else 1
                db.execute('INSERT OR REPLACE INTO observations VALUES (?,?,?,?)',
                           (source['id'], key, signal, revision))
                if signal and (old_source or include_existing):
                    db.execute('INSERT INTO events(source,reference,signal,observed_at) VALUES (?,?,?,?)',
                               (source['id'], safe_reference(source['kind'], row['reference']), signal, now))

    def deliver_one(self, client):
        now = self.clock()
        # 由入口持有进程锁。先落盘节流时间，即使崩溃/重启也不密集发送。
        with self.transaction() as db:
            if now < db.execute('SELECT next_at FROM throttle WHERE id=1').fetchone()[0]:
                return 'waiting'
            event = db.execute('''SELECT events.*,sources.kind FROM events JOIN sources ON sources.id=events.source
                                  WHERE sent_at IS NULL AND events.next_at<=? ORDER BY events.id LIMIT 1''', (now,)).fetchone()
            if not event:
                return 'idle'
            db.execute('UPDATE throttle SET next_at=? WHERE id=1', (now + 4,))
        state = {'failed': '任务失败', 'review': '需要人工核查',
                 'completion_date_required': '已完成，但缺少可靠完成日期，需要人工核查'}[event['signal']]
        observed = datetime.fromtimestamp(event['observed_at'], BEIJING).strftime('%Y-%m-%d %H:%M:%S')
        content = (f'云跃异常通知\n业务：{SCHEMAS[event["kind"]][4]}\n来源：{event["source"]}\n'
                   f'任务：{event["reference"]}\n状态：{state}\n发现时间：{observed}（北京时间）\n'
                   f'通知编号：{event["source"]}-{event["id"]}\n请在对应机器的任务记录中核查。')
        try:
            client.send(content)
        except NotificationError:
            with self.transaction() as db:
                attempts = event['attempts'] + 1
                db.execute('UPDATE events SET attempts=?,next_at=? WHERE id=?',
                           (attempts, self.clock() + min(3600, 60 * 2 ** min(attempts - 1, 6)), event['id']))
            return 'retry'
        with self.transaction() as db:
            db.execute('UPDATE events SET sent_at=? WHERE id=?', (self.clock(), event['id']))
        return 'sent'


def scan(store, sources, *, include_existing=False):
    unavailable = []
    for source in sources:
        try:
            rows = read_source(source)
        except (OSError, sqlite3.Error):
            unavailable.append(source['id'])
            continue
        store.observe(source, rows, include_existing=include_existing)
    return unavailable


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='仓库外 JSON 配置文件')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true', help='只读检查数据源，不创建通知库或发送')
    modes.add_argument('--test', action='store_true', help='显式发送一条不含业务数据的测试通知')
    modes.add_argument('--once', action='store_true', help='扫描一次，最多发送一条到期通知')
    modes.add_argument('--watch', action='store_true', help='持续扫描和重试，不执行业务')
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
        if not Path(config['database']).is_absolute() or type(config.get('include_existing', False)) is not bool:
            raise NotificationError('通知库需使用绝对路径；include_existing 必须为布尔值')
        sources = sources_from_config(config)
        client = DingTalk(**config['dingtalk'])
        if args.check:
            failed = []
            for source in sources:
                try:
                    read_source(source)
                except (OSError, sqlite3.Error):
                    failed.append(source['id'])
            print(json.dumps({'unavailable_sources': failed}, ensure_ascii=False))
            return 2 if failed else 0
        lock_id = hashlib.sha256(str(Path(config['database']).resolve()).encode()).hexdigest()
        with environment_lock(lock_id, Path(config['database']).parent / 'notification_locks'):
            if args.test:
                client.send('云跃异常通知\n钉钉接入测试：账号创建、邀请审批、绑卡异常通知通道。')
                print('钉钉已确认测试通知送达')
                return 0
            store = NotificationStore(config['database'])
            interval = max(4, min(60, int(config.get('poll_seconds', 10))))
            while True:
                failed = scan(store, sources, include_existing=config.get('include_existing', False))
                delivery = store.deliver_one(client)
                print(json.dumps({'unavailable_sources': failed, 'delivery': delivery}, ensure_ascii=False), flush=True)
                if args.once:
                    return 2 if failed or delivery == 'retry' else 0
                time.sleep(interval)
    except KeyboardInterrupt:
        print('通知程序已停止，待发送通知保留')
        return 130
    except Exception:
        print('通知程序停止，请核对外部配置、数据源及通知库；未输出密钥或第三方错误原文')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
