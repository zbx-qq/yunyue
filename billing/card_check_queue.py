"""第三种专用队列：尾号核对及菜单点击状态，与审批数据库隔离。"""
from shared.paths import PROJECT_ROOT

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from billing.result_protocol import initialize_outbox, save_outcome


PROJECT = PROJECT_ROOT
DEFAULT_DB = PROJECT / 'work' / 'billing_card_check' / 'tasks.sqlite3'
APPROVAL_DB = PROJECT / 'work' / 'webhook' / 'messages.sqlite3'


class CheckConflict(ValueError):
    pass


@contextmanager
def connection(database):
    if Path(database).resolve() == APPROVAL_DB.resolve():
        raise ValueError('尾号核对不能使用审批数据库')
    db = sqlite3.connect(database, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(database=DEFAULT_DB):
    if Path(database).resolve() == APPROVAL_DB.resolve():
        raise ValueError('尾号核对不能使用审批数据库')
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    with connection(database) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('''CREATE TABLE IF NOT EXISTS card_checks (
            receipt_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
            parameters TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
            available_at REAL NOT NULL DEFAULT 0, menu_attempted INTEGER NOT NULL DEFAULT 0,
            default_attempted INTEGER NOT NULL DEFAULT 0,
            confirmation_attempted INTEGER NOT NULL DEFAULT 0,
            done_attempted INTEGER NOT NULL DEFAULT 0)''')
        if 'menu_attempted' not in {row[1] for row in db.execute('PRAGMA table_info(card_checks)')}:
            db.execute('ALTER TABLE card_checks ADD COLUMN menu_attempted INTEGER NOT NULL DEFAULT 0')
        if 'default_attempted' not in {row[1] for row in db.execute('PRAGMA table_info(card_checks)')}:
            db.execute('ALTER TABLE card_checks ADD COLUMN default_attempted INTEGER NOT NULL DEFAULT 0')
        if 'confirmation_attempted' not in {row[1] for row in db.execute('PRAGMA table_info(card_checks)')}:
            db.execute('ALTER TABLE card_checks ADD COLUMN confirmation_attempted INTEGER NOT NULL DEFAULT 0')
        if 'done_attempted' not in {row[1] for row in db.execute('PRAGMA table_info(card_checks)')}:
            db.execute('ALTER TABLE card_checks ADD COLUMN done_attempted INTEGER NOT NULL DEFAULT 0')
        initialize_outbox(db)


def enqueue(database, request_id, parameters):
    # 从固定白名单再次选取，禁止调用方误把完整卡数据写入专用数据库。
    safe = {key: parameters[key] for key in
            ('asset_id', 'payment_account_id', 'business_id', 'last4', 'environment_ids')}
    if 'task_id' in parameters:
        safe['task_id'] = parameters['task_id']
    if 'return_fields' in parameters:
        safe['return_fields'] = parameters['return_fields']
    canonical = json.dumps(safe, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    now, receipt = time.time(), str(uuid.uuid4())
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM card_checks WHERE request_id=?', (request_id,)).fetchone()
        if row:
            if row['parameters'] != canonical:
                raise CheckConflict('request_id 已用于其他核对数据')
            return dict(receipt_id=row['receipt_id'], request_id=request_id, duplicate=True, status=row['status'])
        db.execute('''INSERT INTO card_checks(receipt_id,request_id,parameters,created_at,updated_at)
                      VALUES (?,?,?,?,?)''', (receipt, request_id, canonical, now, now))
    return dict(receipt_id=receipt, request_id=request_id, duplicate=False, status='pending')


def get_result(database, receipt):
    with connection(database) as db:
        row = db.execute('SELECT * FROM card_checks WHERE receipt_id=?', (receipt,)).fetchone()
    if not row:
        return None
    return dict(receipt_id=row['receipt_id'], request_id=row['request_id'], status=row['status'],
                result=json.loads(row['result']) if row['result'] else None)


def claim(database):
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM card_checks WHERE status='pending' AND available_at<=? ORDER BY created_at,rowid LIMIT 1",
                         (time.time(),)).fetchone()
        if not row:
            return None
        db.execute("UPDATE card_checks SET status='processing',updated_at=? WHERE receipt_id=?",
                   (time.time(), row['receipt_id']))
        return dict(receipt_id=row['receipt_id'], parameters=json.loads(row['parameters']))


def finish(database, receipt, result):
    status = result.get('status')
    if status not in ('matched', 'menu_opened', 'default_confirmation_ready', 'default_success_ready', 'default_done_closed', 'default_verified', 'not_matched', 'needs_review'):
        raise ValueError('核对结果状态无效')
    # 回包也只保留固定字段，避免异常处理意外保存页面或请求原文。
    safe = {key: result[key] for key in ('status', 'matched', 'matching_card_count', 'environment_id', 'reason',
                                      'menu_click_attempted', 'menu_clicked', 'menu_opened',
                                      'default_click_attempted', 'default_menu_clicked',
                                      'confirmation_ready', 'default_confirmed', 'confirmation_click_attempted',
                                      'confirmation_clicked', 'default_success_ready', 'done_clicked',
                                      'done_click_attempted', 'success_closed', 'target_is_default',
                                      'default_count', 'other_default_count')
            if key in result}
    with connection(database) as db:
        row = db.execute('SELECT request_id,parameters FROM card_checks WHERE receipt_id=?', (receipt,)).fetchone()
        changed = db.execute("UPDATE card_checks SET status=?,result=?,updated_at=? WHERE receipt_id=? AND status='processing'",
                             (status, json.dumps(safe, ensure_ascii=False), time.time(), receipt)).rowcount
        if changed != 1:
            raise ValueError('核对任务不是当前处理状态')
        save_outcome(db, receipt, row['request_id'], json.loads(row['parameters']).get('return_fields', {}), safe)


def defer(database, receipt, delay=10):
    with connection(database) as db:
        db.execute("UPDATE card_checks SET status='pending',available_at=?,updated_at=? WHERE receipt_id=? AND status='processing' AND menu_attempted=0",
                   (time.time() + delay, time.time(), receipt))


def mark_menu_attempt(database, receipt):
    """先落盘，再调用浏览器点击；同一个任务永远不自动重做菜单点击。"""
    with connection(database) as db:
        db.execute('PRAGMA synchronous=FULL')
        changed = db.execute("UPDATE card_checks SET menu_attempted=1,updated_at=? WHERE receipt_id=? AND status='processing' AND menu_attempted=0",
                             (time.time(), receipt)).rowcount
        if changed != 1:
            raise RuntimeError('菜单点击已有记录或任务状态已变化')


def mark_default_attempt(database, receipt):
    """目标卡菜单项点击前落盘，必须已有三个点点击记录，禁止重复提交。"""
    with connection(database) as db:
        db.execute('PRAGMA synchronous=FULL')
        changed = db.execute("UPDATE card_checks SET default_attempted=1,updated_at=? WHERE receipt_id=? AND status='processing' AND menu_attempted=1 AND default_attempted=0",
                             (time.time(), receipt)).rowcount
        if changed != 1:
            raise RuntimeError('Set as default 点击已有记录或任务状态已变化')


def recover_reads(database):
    """已记录菜单点击的异常退出任务待核查；其余未完成读取可恢复。"""
    with connection(database) as db:
        db.execute('BEGIN IMMEDIATE')
        interrupted = db.execute("SELECT receipt_id,request_id,parameters FROM card_checks WHERE status='processing'").fetchall()
        done_result = json.dumps(dict(status='needs_review', matched=True, menu_click_attempted=True,
                                      default_click_attempted=True, confirmation_click_attempted=True,
                                      done_click_attempted=True, success_closed=False, default_confirmed=False,
                                      reason='default_done_step_interrupted'))
        db.execute("UPDATE card_checks SET status='needs_review',result=?,updated_at=? WHERE status='processing' AND done_attempted=1",
                   (done_result, time.time()))
        submitted_result = json.dumps(dict(status='needs_review', matched=True, menu_click_attempted=True,
                                           default_click_attempted=True, confirmation_click_attempted=True,
                                           default_success_ready=False, default_confirmed=False,
                                           reason='default_confirmation_step_interrupted'))
        db.execute("UPDATE card_checks SET status='needs_review',result=?,updated_at=? WHERE status='processing' AND confirmation_attempted=1",
                   (submitted_result, time.time()))
        result = json.dumps(dict(status='needs_review', matched=True, menu_click_attempted=True,
                                 menu_opened=False, reason='menu_step_interrupted'))
        default_result = json.dumps(dict(status='needs_review', matched=True, menu_click_attempted=True,
                                         default_click_attempted=True, confirmation_ready=False,
                                         default_confirmed=False, reason='default_menu_step_interrupted'))
        # 已记录菜单项点击的任务不能在服务重启时重做任何浏览器步骤。
        db.execute("UPDATE card_checks SET status='needs_review',result=?,updated_at=? WHERE status='processing' AND default_attempted=1",
                   (default_result, time.time()))
        db.execute("UPDATE card_checks SET status='needs_review',result=?,updated_at=? WHERE status='processing' AND menu_attempted=1",
                   (result, time.time()))
        db.execute("UPDATE card_checks SET status='pending',available_at=0 WHERE status='processing' AND menu_attempted=0 AND default_attempted=0 AND confirmation_attempted=0 AND done_attempted=0")
        for row in interrupted:
            outcome = db.execute('SELECT status,result FROM card_checks WHERE receipt_id=?', (row['receipt_id'],)).fetchone()
            if outcome['status'] == 'needs_review':
                save_outcome(db, row['receipt_id'], row['request_id'],
                             json.loads(row['parameters']).get('return_fields', {}), json.loads(outcome['result']))


def mark_confirmation_attempt(database, receipt):
    """确认按钮点击前落盘；先前两个点击必须已有记录，确认永不重复提交。"""
    with connection(database) as db:
        db.execute('PRAGMA synchronous=FULL')
        changed = db.execute("UPDATE card_checks SET confirmation_attempted=1,updated_at=? WHERE receipt_id=? AND status='processing' AND menu_attempted=1 AND default_attempted=1 AND confirmation_attempted=0",
                             (time.time(), receipt)).rowcount
        if changed != 1:
            raise RuntimeError('确认点击已有记录或任务状态已变化')


def mark_done_attempt(database, receipt):
    """Done 点击前落盘；先前点击均有记录，避免重启后重复操作。"""
    with connection(database) as db:
        db.execute('PRAGMA synchronous=FULL')
        changed = db.execute("UPDATE card_checks SET done_attempted=1,updated_at=? WHERE receipt_id=? AND status='processing' AND menu_attempted=1 AND default_attempted=1 AND confirmation_attempted=1 AND done_attempted=0",
                             (time.time(), receipt)).rowcount
        if changed != 1:
            raise RuntimeError('Done 点击已有记录或任务状态已变化')


@contextmanager
def consumer_lock(database):
    path = Path(str(database) + '.worker.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open('a+b')
    windows = __import__('os').name == 'nt'
    try:
        if windows:
            import msvcrt
            if path.stat().st_size == 0:
                lock.write(b'0'); lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError('尾号核对消费者已经运行') from None
    try:
        yield
    finally:
        if windows:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
