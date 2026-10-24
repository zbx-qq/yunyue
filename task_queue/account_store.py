"""账号创建独立队列；创建执行与编号回填分离，原邀请库不变。"""
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from shared.paths import PROJECT_ROOT
from task_queue.account_secrets import AccountCipher
from task_queue.sheet_accounts import SheetError, completion_date, serial_number


DEFAULT_DATABASE = PROJECT_ROOT / 'work/account_queue/tasks.sqlite3'
ENVIRONMENT = re.compile(r'[A-Za-z0-9_-]{1,100}')


class AccountStateError(RuntimeError):
    pass


class AccountStore:
    def __init__(self, database, source, *, cipher=None, clock=time.time):
        self.database, self.source = Path(database), source
        self.cipher, self.clock = cipher or AccountCipher(), clock
        self.lock_directory = self.database.parent / (self.database.name + '.locks')

    @contextmanager
    def transaction(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        guard = self.database.with_suffix('.initialized')
        if guard.exists() and not self.database.is_file():
            raise AccountStateError('账号队列丢失，请恢复原库，禁止重新创建')
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('BEGIN IMMEDIATE')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                if guard.exists() or connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                    raise AccountStateError('账号队列版本损坏，禁止重建')
                connection.execute('CREATE TABLE source (value TEXT NOT NULL)')
                connection.execute('INSERT INTO source VALUES (?)', (self.source,))
                connection.execute('''CREATE TABLE account_tasks (
                    task_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    payload BLOB, address BLOB, state TEXT NOT NULL,
                    environment_id TEXT UNIQUE, serial_number TEXT,
                    reason TEXT NOT NULL DEFAULT '', report_attempts INTEGER NOT NULL DEFAULT 0,
                    next_report REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                )''')
                connection.execute('PRAGMA user_version=1')
                version = 1
            if version == 1:
                connection.execute('ALTER TABLE account_tasks ADD COLUMN completed_on TEXT')
                connection.execute("UPDATE account_tasks SET reason='completion_date_required' WHERE state='completed'")
                connection.execute('PRAGMA user_version=2')
                version = 2
            if version == 2:
                connection.execute("ALTER TABLE account_tasks ADD COLUMN page_creation_result TEXT NOT NULL DEFAULT ''")
                connection.execute('PRAGMA user_version=3')
            elif version != 3:
                raise AccountStateError('不支持的账号队列版本')
            source = connection.execute('SELECT value FROM source').fetchall()
            if len(source) != 1 or source[0][0] != self.source:
                raise AccountStateError('此数据库属于其他表格来源，禁止混用')
            yield connection
            connection.commit()
            if not guard.exists():
                with guard.open('xb') as handle:
                    handle.write(b'1')
                    handle.flush()
                    os.fsync(handle.fileno())
        except (sqlite3.Error, OSError):
            connection.rollback()
            raise AccountStateError('账号队列无法可靠读写，停止执行') from None
        finally:
            connection.close()

    def ingest(self, accounts):
        # 验证整批后才写入；凭据和回填邮箱分别加密，完成后可单独清除凭据。
        sealed = [(a, self.cipher.seal(a.config, a.task_id),
                   self.cipher.seal({'email': a.email}, a.task_id)) for a in accounts]
        inserted = 0
        with self.transaction() as db:
            for account, payload, address in sealed:
                old = db.execute('SELECT * FROM account_tasks WHERE task_id=?', (account.task_id,)).fetchone()
                if old:
                    if old['fingerprint'] != account.fingerprint and old['state'] == 'pending':
                        db.execute("UPDATE account_tasks SET state='review', reason='source_changed', updated_at=? WHERE task_id=?",
                                   (self.clock(), account.task_id))
                    continue  # 失败/成功/回填均不因再次扫描 NEW 而重置。
                db.execute('''INSERT INTO account_tasks
                    (task_id,fingerprint,payload,address,state,created_at,updated_at)
                    VALUES (?,?,?,?,'pending',?,?)''',
                           (account.task_id, account.fingerprint, payload, address, self.clock(), self.clock()))
                inserted += 1
        return inserted

    def get(self, task_id):
        with self.transaction() as db:
            row = db.execute('SELECT * FROM account_tasks WHERE task_id=?', (task_id,)).fetchone()
            return dict(row) if row else None

    def refresh_uncreated(self, account):
        """Only an uncreated pending/source-changed task may adopt current sheet data."""
        payload = self.cipher.seal(account.config, account.task_id)
        address = self.cipher.seal({'email': account.email}, account.task_id)
        with self.transaction() as db:
            old = db.execute('SELECT * FROM account_tasks WHERE task_id=?', (account.task_id,)).fetchone()
            if old is None:
                db.execute('''INSERT INTO account_tasks
                    (task_id,fingerprint,payload,address,state,created_at,updated_at)
                    VALUES (?,?,?,?,'pending',?,?)''',
                    (account.task_id, account.fingerprint, payload, address, self.clock(), self.clock()))
                return True
            eligible = old['state'] == 'pending' or (old['state'] == 'review' and old['reason'] == 'source_changed')
            if (not eligible or old['environment_id'] is not None or old['serial_number'] is not None
                    or old['completed_on'] is not None or old['page_creation_result']):
                return False
            db.execute("""UPDATE account_tasks SET fingerprint=?,payload=?,address=?,state='pending',
                reason='',updated_at=? WHERE task_id=?""",
                (account.fingerprint, payload, address, self.clock(), account.task_id))
            return True

    def rows(self, state):
        with self.transaction() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM account_tasks WHERE state=? ORDER BY created_at,rowid', (state,))]

    def counts(self):
        with self.transaction() as db:
            return dict(db.execute('SELECT state,COUNT(*) FROM account_tasks GROUP BY state').fetchall())

    def recover(self):
        # 必须在持有协调器锁、确认旧协调器不在运行后调用；不自动重发业务。
        with self.transaction() as db:
            return db.execute("UPDATE account_tasks SET state='review',reason='interrupted',updated_at=? WHERE state='running'",
                              (self.clock(),)).rowcount

    def begin(self, task_id, *, fingerprint=None):
        with self.transaction() as db:
            return bool(db.execute("UPDATE account_tasks SET state='running',updated_at=? WHERE task_id=? AND state='pending' AND (? IS NULL OR fingerprint=?)",
                                   (self.clock(), task_id, fingerprint, fingerprint)).rowcount)

    def bind_environment(self, task_id, environment_id):
        if not isinstance(environment_id, str) or not ENVIRONMENT.fullmatch(environment_id):
            raise AccountStateError('执行器返回的环境 ID 无效')
        with self.transaction() as db:
            row = db.execute('SELECT * FROM account_tasks WHERE task_id=?', (task_id,)).fetchone()
            if not row or row['state'] != 'running' or row['environment_id'] not in (None, environment_id):
                raise AccountStateError('任务或环境归属冲突，停止创建')
            db.execute('UPDATE account_tasks SET environment_id=?,updated_at=? WHERE task_id=?',
                       (environment_id, self.clock(), task_id))

    def stop(self, task_id, reason='execution_uncertain', *, failed=False):
        allowed = {'execution_failed', 'execution_review', 'execution_uncertain', 'source_changed', 'source_ineligible'}
        if reason not in allowed:
            reason = 'execution_uncertain'
        with self.transaction() as db:
            db.execute("UPDATE account_tasks SET state=?,reason=?,updated_at=? WHERE task_id=? AND state IN ('pending','running')",
                       ('failed' if failed else 'review', reason, self.clock(), task_id))

    def complete(self, task_id, environment_id, completed_on=None, *, page_creation_result=''):
        # 成功必须先可靠持久化。后续查编号/写表失败不再进入 execute。
        if page_creation_result not in ('', '无法创建主页'):
            raise AccountStateError('主页创建结果无效，禁止回填')
        self.bind_environment(task_id, environment_id)
        try:
            completed_on = completion_date(completed_on)
        except SheetError:
            # 业务已成功但日期缺失/无效，仍记录 completed，绝不因此重跑创建。
            completed_on = None
        reason = '' if completed_on else 'completion_date_required'
        with self.transaction() as db:
            if db.execute("UPDATE account_tasks SET state='completed',payload=NULL,reason=?,completed_on=?,page_creation_result=?,updated_at=? WHERE task_id=? AND state='running' AND environment_id=?",
                          (reason, completed_on, page_creation_result, self.clock(), task_id, environment_id)).rowcount != 1:
                raise AccountStateError('完成结果未保存，禁止继续回填')

    def save_number(self, task_id, value):
        value = serial_number(value)
        with self.transaction() as db:
            row = db.execute('SELECT * FROM account_tasks WHERE task_id=?', (task_id,)).fetchone()
            if not row or row['state'] != 'completed' or row['serial_number'] not in (None, value):
                raise AccountStateError('任务编号冲突')
            db.execute('UPDATE account_tasks SET serial_number=?,updated_at=? WHERE task_id=?',
                       (value, self.clock(), task_id))

    def report_failed(self, task_id):
        with self.transaction() as db:
            row = db.execute('SELECT report_attempts FROM account_tasks WHERE task_id=? AND state=\'completed\'', (task_id,)).fetchone()
            if row:
                attempts = row[0] + 1
                delay = min(3600, 30 * 2 ** min(attempts - 1, 7))
                db.execute("UPDATE account_tasks SET reason='writeback_pending',report_attempts=?,next_report=?,updated_at=? WHERE task_id=?",
                           (attempts, self.clock() + delay, self.clock(), task_id))

    def reported(self, task_id):
        with self.transaction() as db:
            db.execute("UPDATE account_tasks SET state='reported',address=NULL,reason='',updated_at=? WHERE task_id=? AND state='completed' AND serial_number IS NOT NULL AND completed_on IS NOT NULL",
                       (self.clock(), task_id))

    def resume(self, task_id):
        with self.transaction() as db:
            if db.execute("UPDATE account_tasks SET state='pending',reason='',updated_at=? WHERE task_id=? AND state IN ('failed','review') AND environment_id IS NOT NULL AND payload IS NOT NULL",
                          (self.clock(), task_id)).rowcount != 1:
                raise AccountStateError('只允许明确绑定原环境的失败/核查任务续跑；环境不明需先在业务索引人工核实')
