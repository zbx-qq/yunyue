"""绑卡独立队列：加密待执行载荷、幂等接收、开始后不自动重跑。"""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from shared.paths import PROJECT_ROOT
from billing.secure_store import TaskVault
from billing.card_check_queue import consumer_lock
from billing.result_protocol import initialize_outbox, save_outcome

DEFAULT_DB = PROJECT_ROOT / 'work/billing_binding/tasks.sqlite3'
PROTECTED_DATABASES = (PROJECT_ROOT / 'work/webhook/messages.sqlite3',
                       PROJECT_ROOT / 'work/billing_card_check/tasks.sqlite3')
STAGES = ('claimed', 'connecting', 'workflow_started', 'card_save', 'card_done',
          'verify_card', 'set_default', 'finished')


class BindingConflict(ValueError):
    pass


@contextmanager
def connection(database):
    if Path(database).resolve() in [p.resolve() for p in PROTECTED_DATABASES]:
        raise ValueError('绑卡库必须与审批及尾号库隔离')
    db = sqlite3.connect(database, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name IN ('approval_tasks','card_checks')").fetchone():
            raise ValueError('绑卡库不能复用其他业务数据库')
        db.execute('PRAGMA synchronous=FULL')
        with db:
            yield db
    finally:
        db.close()


def initialize(database=DEFAULT_DB):
    if Path(database).resolve() in [p.resolve() for p in PROTECTED_DATABASES]:
        raise ValueError('绑卡库必须与审批及尾号库隔离')
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    with connection(database) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('''CREATE TABLE IF NOT EXISTS bindings (
            receipt_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
            fingerprint TEXT NOT NULL, payload BLOB, status TEXT NOT NULL DEFAULT 'pending',
            stage TEXT NOT NULL DEFAULT 'claimed', result TEXT, available_at REAL NOT NULL DEFAULT 0,
            created_at REAL NOT NULL, updated_at REAL NOT NULL)''')
        if 'return_fields' not in {row[1] for row in db.execute('PRAGMA table_info(bindings)')}:
            db.execute("ALTER TABLE bindings ADD COLUMN return_fields TEXT NOT NULL DEFAULT '{}'")
        initialize_outbox(db)
        db.execute('BEGIN IMMEDIATE')
        if not Path(str(database) + '.key.dpapi').exists() and db.execute('SELECT 1 FROM bindings LIMIT 1').fetchone():
            raise RuntimeError('已有任务的存储密钥缺失，不能创建替代密钥')
        return TaskVault.load(str(database) + '.key.dpapi')


def enqueue(database, vault, request_id, parameters):
    canonical = json.dumps(parameters, sort_keys=True, separators=(',', ':'),
                           ensure_ascii=False, allow_nan=False).encode('utf-8')
    fingerprint = vault.fingerprint(canonical)
    receipt, now = str(uuid.uuid4()), time.time()
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT receipt_id,status,fingerprint FROM bindings WHERE request_id=?',
                         (request_id,)).fetchone()
        if row:
            if row['fingerprint'] != fingerprint:
                raise BindingConflict('request_id 已用于其他绑卡数据')
            return dict(receipt_id=row['receipt_id'], request_id=request_id,
                        duplicate=True, status=row['status'])
        db.execute('INSERT INTO bindings(receipt_id,request_id,fingerprint,payload,created_at,updated_at,return_fields) '
                   'VALUES (?,?,?,?,?,?,?)', (receipt, request_id, fingerprint, vault.seal(canonical, receipt), now, now,
                    json.dumps(parameters.get('return_fields', {}), ensure_ascii=False, allow_nan=False)))
    return dict(receipt_id=receipt, request_id=request_id, duplicate=False, status='pending')


def claim(database):
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT receipt_id,payload FROM bindings WHERE status='pending' AND available_at<=? "
                         'ORDER BY created_at,rowid LIMIT 1', (time.time(),)).fetchone()
        if row is None:
            return None
        db.execute("UPDATE bindings SET status='processing',stage='claimed',updated_at=? WHERE receipt_id=?",
                   (time.time(), row['receipt_id']))
        return dict(row)


def checkpoint(database, receipt, stage):
    if stage not in STAGES:
        raise ValueError('绑卡阶段无效')
    with connection(database) as db:
        allowed = {'connecting': ('claimed', 'connecting'), 'workflow_started': ('claimed', 'connecting'),
                   'card_save': ('workflow_started',), 'card_done': ('card_save',),
                   'verify_card': ('card_done',), 'set_default': ('card_done',)}
        if stage not in allowed:
            raise ValueError('绑卡阶段转换无效')
        previous = allowed[stage]
        placeholders = ','.join('?' for _ in previous)
        if db.execute("UPDATE bindings SET stage=?,updated_at=? WHERE receipt_id=? AND status='processing' "
                      f"AND stage IN ({placeholders})", (stage, time.time(), receipt, *previous)).rowcount != 1:
            raise RuntimeError('绑卡任务状态已变化')


def finish(database, receipt, result):
    if result.get('status') not in ('binding_verified', 'needs_review', 'failed'):
        raise ValueError('绑卡结果无效')
    safe = {key: result[key] for key in ('status', 'reason', 'flow', 'card_verified', 'default_confirmed')
            if key in result}
    with connection(database) as db:
        row = db.execute('SELECT request_id,return_fields FROM bindings WHERE receipt_id=?', (receipt,)).fetchone()
        if db.execute("UPDATE bindings SET status=?,result=?,payload=NULL,updated_at=? "
                      "WHERE receipt_id=? AND status='processing'",
                      (safe['status'], json.dumps(safe), time.time(), receipt)).rowcount != 1:
            raise RuntimeError('绑卡任务不是执行状态')
        save_outcome(db, receipt, row['request_id'], json.loads(row['return_fields']), safe)


def defer(database, receipt):
    with connection(database) as db:
        if db.execute("UPDATE bindings SET status='pending',available_at=?,updated_at=? "
                      "WHERE receipt_id=? AND status='processing' AND stage IN ('claimed','connecting')",
                      (time.time() + 10, time.time(), receipt)).rowcount != 1:
            raise RuntimeError('已开始页面操作的任务不能重排')


def recover(database):
    # 连同仅开始连接的任务也保守停止；不根据崩溃时间猜测是否已经发生页面动作。
    result = json.dumps(dict(status='needs_review', reason='execution_interrupted'))
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute("SELECT receipt_id,request_id,return_fields FROM bindings WHERE status='processing'").fetchall()
        db.execute("UPDATE bindings SET status='needs_review',result=?,payload=NULL,updated_at=? "
                   "WHERE status='processing'", (result, time.time()))
        for row in rows:
            save_outcome(db, row['receipt_id'], row['request_id'], json.loads(row['return_fields']), json.loads(result))


def get_result(database, receipt):
    with connection(database) as db:
        row = db.execute('SELECT receipt_id,request_id,status,stage,result FROM bindings WHERE receipt_id=?',
                         (receipt,)).fetchone()
    if row is None:
        return None
    return dict(receipt_id=row['receipt_id'], request_id=row['request_id'], status=row['status'],
                stage=row['stage'], result=json.loads(row['result']) if row['result'] else None)
