"""批量任务的持久化索引；只保存摘要、环境 ID 和固定状态，不保存账号原文。"""
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from account_creation.api_diagnostics import ApiDiagnostic
from account_creation.completion_date import valid_completion_date
from shared.paths import PROJECT_ROOT


DEFAULT_DATABASE = PROJECT_ROOT / 'work/account_creation/batch/tasks.sqlite3'
HEX = re.compile(r'[a-f0-9]{64}')
ENVIRONMENT = re.compile(r'[A-Za-z0-9_-]{1,100}')
CREATION = {'pending', 'creating', 'uncertain', 'rejected', 'ready'}
OUTCOMES = {'pending', 'running', 'failed', 'completed'}
CLOSE = {'pending', 'closed'}
TASK_COLUMNS = {'account', 'fingerprint', 'creation', 'environment', 'images_ready',
                'outcome', 'close_state', 'token', 'reason', 'diagnostic', 'completed_on', 'page_creation_result'}


class BatchStateError(RuntimeError):
    """固定的脱敏错误；禁止删库重建或重置创建/注册状态。"""


class BatchStore:
    def __init__(self, database=DEFAULT_DATABASE):
        self.database = Path(database)
        self.locks = self.database.parent / 'locks'

    @contextmanager
    def transaction(self):
        connection = None
        try:
            self.database.parent.mkdir(parents=True, exist_ok=True)
            # 独立哨兵防止数据库丢失后被误当成全新批次。
            guard = self.database.with_suffix('.initialized')
            if guard.exists() and not self.database.is_file():
                raise BatchStateError('批量索引缺失，请恢复原记录；禁止重新创建')
            connection = sqlite3.connect(self.database, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('BEGIN IMMEDIATE')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                # 仅全新空数据库允许初始化；现有记录的版本损坏不能清空恢复。
                if guard.exists() or connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                    raise BatchStateError('批量索引版本异常，请核查原记录')
                connection.execute('''CREATE TABLE tasks (
                    account TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    creation TEXT NOT NULL, environment TEXT UNIQUE,
                    images_ready INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT NOT NULL DEFAULT 'pending',
                    close_state TEXT NOT NULL DEFAULT 'pending',
                    token TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT ''
                )''')
                connection.execute('PRAGMA user_version=1')
                version = 1
            if version == 1:
                # 保留所有旧任务、环境ID和状态，只增加固定诊断字段。
                connection.execute("ALTER TABLE tasks ADD COLUMN diagnostic TEXT NOT NULL DEFAULT ''")
                connection.execute('PRAGMA user_version=2')
                version = 2
            if version == 2:
                # 历史完成项缺乏日期证据，保留 NULL，不以迁移日期或文件时间推算。
                connection.execute('ALTER TABLE tasks ADD COLUMN completed_on TEXT')
                connection.execute('''CREATE TABLE queue_tasks (
                    task_id TEXT PRIMARY KEY, account TEXT NOT NULL
                )''')
                connection.execute('PRAGMA user_version=3')
                version = 3
            if version == 3:
                connection.execute("ALTER TABLE tasks ADD COLUMN page_creation_result TEXT NOT NULL DEFAULT ''")
                connection.execute('PRAGMA user_version=4')
            elif version != 4:
                raise BatchStateError('批量索引版本不支持，请核查原记录')
            yield connection
            connection.commit()
            # 哨兵先于任何外部业务操作存在；失败则调用方不得执行创建。
            if not guard.exists():
                with guard.open('xb') as handle:
                    handle.write(b'1')
                    handle.flush()
                    import os
                    os.fsync(handle.fileno())
        except (sqlite3.Error, OSError):
            if connection is not None:
                connection.rollback()
            raise BatchStateError('批量索引无法可靠读写，请核查；不会绕过记录执行') from None
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def validate(row):
        if row is None:
            return None
        row = dict(row)
        if set(row) != TASK_COLUMNS:
            raise BatchStateError('批量索引字段缺失或异常，请核查；不会重建任务')
        try:
            if row.get('diagnostic', ''):
                ApiDiagnostic.decode(row['diagnostic'])
        except (ValueError, TypeError):
            raise BatchStateError('批量诊断记录无效，请核查；不会输出原文') from None
        if (row['page_creation_result'] not in ('', '无法创建主页')
                or row['page_creation_result'] and (row['outcome'] != 'completed' or row['completed_on'] is None)
                or not HEX.fullmatch(row['account']) or not HEX.fullmatch(row['fingerprint'])
                or row['creation'] not in CREATION or row['outcome'] not in OUTCOMES
                or row['close_state'] not in CLOSE or row['images_ready'] not in (0, 1)
                or (row['environment'] is not None and not ENVIRONMENT.fullmatch(row['environment']))
                or (row['creation'] == 'ready') != (row['environment'] is not None)
                or row['outcome'] in ('running', 'completed') and row['creation'] != 'ready'
                or row['images_ready'] and row['creation'] != 'ready'
                or row['outcome'] in ('running', 'completed') and (not row['images_ready'] or not row['token'])
                or row['close_state'] == 'closed' and row['outcome'] != 'completed'
                or row['completed_on'] is not None and (
                    row['outcome'] != 'completed' or not valid_completion_date(row['completed_on']))
                or not re.fullmatch(r'[a-f0-9]{32}|', row['token'])
                or not re.fullmatch(r'[a-z_]{0,64}', row['reason'])):
            raise BatchStateError('批量索引状态冲突，请核查；不会重置记录')
        return row

    def get(self, account, fingerprint=None):
        with self.transaction() as db:
            row = self.validate(db.execute('SELECT * FROM tasks WHERE account=?', (account,)).fetchone())
            if row is not None and fingerprint is not None and row['fingerprint'] != fingerprint:
                raise BatchStateError('该账号的资料、分组或运行配置与原批量记录不同，请先核查')
            return row

    def register(self, account, fingerprint):
        if not HEX.fullmatch(account) or not HEX.fullmatch(fingerprint):
            raise BatchStateError('任务摘要无效')
        with self.transaction() as db:
            db.execute('INSERT OR IGNORE INTO tasks(account,fingerprint,creation) VALUES (?,?,?)',
                       (account, fingerprint, 'pending'))
        return self.get(account, fingerprint)

    def update(self, account, fingerprint, **changes):
        allowed = {'creation', 'environment', 'images_ready', 'outcome', 'close_state', 'token', 'reason',
                   'diagnostic', 'completed_on', 'page_creation_result'}
        if not changes or changes.keys() - allowed:
            raise BatchStateError('批量更新字段无效')
        with self.transaction() as db:
            old = self.validate(db.execute('SELECT * FROM tasks WHERE account=?', (account,)).fetchone())
            if old is None or old['fingerprint'] != fingerprint:
                raise BatchStateError('任务资料与原记录不同，请核查')
            new = self.validate({**old, **changes})
            if (old['environment'] is not None and new['environment'] != old['environment']
                    or old['creation'] != 'pending' and new['creation'] == 'pending'
                    or old['outcome'] == 'completed' and new['outcome'] != 'completed'
                    or old['close_state'] == 'closed' and new['close_state'] != 'closed'
                    or old['images_ready'] and not new['images_ready']
                    or old['completed_on'] is not None and new['completed_on'] != old['completed_on']
                    or old['outcome'] == 'completed' and (new['completed_on'] != old['completed_on']
                        or new['page_creation_result'] != old['page_creation_result'])):
                raise BatchStateError('禁止回退已确认的环境或完成状态')
            if new['creation'] != old['creation'] and new['creation'] not in {
                    'pending': {'creating'}, 'rejected': {'creating'},
                    'creating': {'ready', 'uncertain', 'rejected'}, 'uncertain': {'ready'}, 'ready': set(),
            }[old['creation']]:
                raise BatchStateError('创建进度转换无效，未继续')
            columns = ','.join(f'{key}=?' for key in changes)
            db.execute(f'UPDATE tasks SET {columns} WHERE account=?', (*changes.values(), account))
        return self.get(account, fingerprint)

    def bind_queue_task(self, task_id, account, fingerprint):
        """将来源任务摘要关联原邮箱摘要；不保存来源、邮箱或完整配置。"""
        if (not isinstance(task_id, str) or not re.fullmatch(r'account-[a-f0-9]{64}', task_id)
                or not isinstance(account, str) or not HEX.fullmatch(account)):
            raise BatchStateError('队列任务摘要无效')
        with self.transaction() as db:
            row = self.validate(db.execute('SELECT * FROM tasks WHERE account=?', (account,)).fetchone())
            if row is not None and row['fingerprint'] != fingerprint:
                raise BatchStateError('队列资料与原批量配置不同，请核查')
            binding = db.execute('SELECT account FROM queue_tasks WHERE task_id=?', (task_id,)).fetchone()
            if binding is not None and binding['account'] != account:
                raise BatchStateError('队列任务已关联其他账号，请核查')
            db.execute('INSERT OR IGNORE INTO queue_tasks(task_id,account) VALUES (?,?)', (task_id, account))

    def refresh_uncreated(self, account, previous_fingerprint, fingerprint):
        """Change input only before a creation request; retain the original identity/history."""
        if not all(isinstance(v, str) and HEX.fullmatch(v) for v in (account, previous_fingerprint, fingerprint)):
            raise BatchStateError('任务摘要无效')
        with self.transaction() as db:
            row = self.validate(db.execute('SELECT * FROM tasks WHERE account=?', (account,)).fetchone())
            if row is None:
                return
            if (row['fingerprint'] != previous_fingerprint or row['creation'] not in {'pending', 'rejected'}
                    or row['environment'] is not None or row['images_ready'] or row['token']
                    or row['outcome'] in {'running', 'completed'} or row['completed_on'] is not None):
                raise BatchStateError('已开始创建的环境不能替换原资料')
            db.execute('UPDATE tasks SET fingerprint=? WHERE account=?', (fingerprint, account))
