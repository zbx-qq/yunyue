"""Central ownership for account workers; loss of a heartbeat never reassigns an account."""
from contextlib import contextmanager
import hashlib
import json
import re
from pathlib import Path
import secrets
import sqlite3
import time

from task_queue.account_secrets import AccountCipher


class ClusterError(RuntimeError):
    pass


class ClusterStore:
    def __init__(self, database, *, cipher=None, clock=time.time):
        self.path = Path(database)
        self.cipher, self.clock = cipher or AccountCipher(), clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        guard = self.path.with_suffix('.initialized')
        if guard.exists() and not self.path.exists():
            raise ClusterError('统一任务库缺失，禁止自动重建')
        with self.tx() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2) or guard.exists() and version not in (1, 2):
                raise ClusterError('统一任务库版本异常，禁止自动重建')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS nodes(
                    id TEXT PRIMARY KEY, heartbeat REAL NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1, stop_now INTEGER NOT NULL DEFAULT 0,
                    next_batch REAL NOT NULL DEFAULT 0, details TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS tasks(
                    id TEXT PRIMARY KEY,row_number INTEGER NOT NULL,payload BLOB,
                    fingerprint TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
                    owner TEXT,batch_id TEXT,environment TEXT,serial TEXT,
                    completed_on TEXT,page_result TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '',
                    report_attempts INTEGER NOT NULL DEFAULT 0,next_report REAL NOT NULL DEFAULT 0,
                    created REAL NOT NULL,updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS tasks_state_row ON tasks(state,row_number);
                CREATE INDEX IF NOT EXISTS tasks_updated_id ON tasks(updated DESC,id);
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,node TEXT,
                    row_number INTEGER,event TEXT NOT NULL,details TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS images(
                    kind TEXT NOT NULL,filename TEXT NOT NULL,digest TEXT NOT NULL,position INTEGER NOT NULL,
                    PRIMARY KEY(kind,filename));
                CREATE TABLE IF NOT EXISTS image_assignments(
                    node TEXT NOT NULL,environment TEXT NOT NULL,kind TEXT NOT NULL,
                    filename TEXT NOT NULL,digest TEXT NOT NULL,at REAL NOT NULL,
                    PRIMARY KEY(node,environment,kind));
                CREATE TABLE IF NOT EXISTS pending_closures(task_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS ad_account_results(
                    task_id TEXT PRIMARY KEY,environment TEXT NOT NULL,status TEXT NOT NULL,
                    account_id TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS ad_account_writebacks(
                    task_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                    next_report REAL NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS recovery(
                    task_id TEXT PRIMARY KEY,mode TEXT NOT NULL DEFAULT 'verify',
                    phase TEXT NOT NULL DEFAULT 'manual',rounds INTEGER NOT NULL DEFAULT 0,close_rounds INTEGER NOT NULL DEFAULT 0,
                    next_at REAL NOT NULL DEFAULT 0,window_closed INTEGER,
                    evidence TEXT NOT NULL DEFAULT '',note TEXT NOT NULL DEFAULT '',
                    failure_state TEXT NOT NULL DEFAULT 'failed');
                CREATE INDEX IF NOT EXISTS recovery_phase_time ON recovery(phase,next_at);
            ''')
            from task_queue.account_pipeline import initialize
            initialize(db)
            if 'close_rounds' not in {r[1] for r in db.execute('PRAGMA table_info(recovery)')}:
                db.execute('ALTER TABLE recovery ADD COLUMN close_rounds INTEGER NOT NULL DEFAULT 0')
            if version == 1:
                # Existing failures are not automatically executed by an upgrade. Treat their
                # windows conservatively until an explicit recovery checks/closes the exact ID.
                db.execute('''INSERT OR IGNORE INTO recovery(task_id,mode,phase,window_closed,note,failure_state)
                    SELECT id,CASE WHEN state='close_pending' THEN 'close' ELSE 'verify' END,'manual',0,
                    '升级前遗留任务，等待明确恢复；原窗口状态尚未核查',state FROM tasks
                    WHERE state IN ('failed','review','close_pending') AND environment IS NOT NULL
                      AND payload IS NOT NULL AND owner IS NOT NULL''')
            for key, value in [('enabled', False), ('start_row', None), ('end_row', None),
                               ('last_sync', 0), ('source_error', ''), ('recovery_enabled', False)]:
                db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)', (key, json.dumps(value)))
            # Delayed automatic rounds were removed. Keep explicit retries (next_at=0)
            # and in-flight jobs; cancel only the old automatically scheduled rounds.
            db.execute("UPDATE tasks SET state=CASE WHEN state='retry_wait' THEN 'failed' ELSE state END "
                       "WHERE id IN (SELECT task_id FROM recovery WHERE phase='waiting' AND next_at>0)")
            db.execute("UPDATE recovery SET phase='manual',next_at=0 WHERE phase='waiting' AND next_at>0")
            db.execute('PRAGMA user_version=2')
        if not guard.exists():
            guard.write_text('1', encoding='ascii')

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _set(db, key, value):
        db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (key, json.dumps(value, ensure_ascii=False)))

    @staticmethod
    def _settings(db):
        return {r['key']: json.loads(r['value']) for r in db.execute('SELECT * FROM settings')}

    def settings(self):
        with self.tx() as db:
            return self._settings(db)

    def configure(self, start, end, *, enabled=False):
        if type(start) is not int or type(end) is not int or not 2 <= start <= end <= 100000:
            raise ClusterError('请输入有效的起止行号')
        with self.tx() as db:
            if db.execute("SELECT 1 FROM tasks WHERE state IN ('assigned','running') LIMIT 1").fetchone():
                raise ClusterError('当前有在途任务，先停止领取并等待收尾')
            self._set(db, 'start_row', start)
            self._set(db, 'end_row', end)
            self._set(db, 'enabled', bool(enabled))

    def control(self, action, node=None):
        with self.tx() as db:
            if action in ('pause', 'stop'):
                self._set(db, 'enabled', False)
                self._set(db, 'recovery_enabled', False)
                if action == 'stop':
                    db.execute('UPDATE nodes SET stop_now=1')
            elif action == 'start':
                settings = self._settings(db)
                if settings['start_row'] is None or settings['end_row'] is None:
                    raise ClusterError('先设置本次运行的表格起止行号')
                db.execute('UPDATE nodes SET stop_now=0')
                self._set(db, 'enabled', True)
                self._set(db, 'recovery_enabled', True)
            elif action in ('node_pause', 'node_resume', 'node_stop'):
                if db.execute('SELECT 1 FROM nodes WHERE id=?', (node,)).fetchone() is None:
                    raise ClusterError('节点不存在')
                db.execute('UPDATE nodes SET enabled=?,stop_now=? WHERE id=?',
                           (int(action == 'node_resume'), int(action == 'node_stop'), node))
            else:
                raise ClusterError('不支持的操作')

    def event(self, event, *, node=None, row=None, **details):
        with self.tx() as db:
            db.execute('INSERT INTO events(at,node,row_number,event,details) VALUES (?,?,?,?,?)',
                       (self.clock(), node, row, event, json.dumps(details, ensure_ascii=False)))

    def heartbeat(self, node, details):
        with self.tx() as db:
            db.execute('INSERT INTO nodes(id,heartbeat,details) VALUES (?,?,?) '
                       'ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat,details=excluded.details',
                       (node, self.clock(), json.dumps(details, ensure_ascii=False)))
            row = db.execute('SELECT * FROM nodes WHERE id=?', (node,)).fetchone()
            return {'enabled': bool(row['enabled']), 'stop_now': bool(row['stop_now']),
                    'production_enabled': self._settings(db)['enabled'] or self._settings(db)['recovery_enabled']}

    def seed_history(self, records):
        """Historical bound accounts are excluded, even if Google still has an empty serial."""
        with self.tx() as db:
            for r in records:
                if not r.get('environment'):
                    continue
                old = db.execute('SELECT state,environment FROM tasks WHERE id=?', (r['id'],)).fetchone()
                if old and old['state'] == 'pending' and not old['environment']:
                    db.execute('DELETE FROM tasks WHERE id=?', (r['id'],))
                db.execute('''INSERT OR IGNORE INTO tasks
                    (id,row_number,fingerprint,state,owner,environment,serial,completed_on,page_result,reason,created,updated)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (r['id'], r['row_number'], r.get('fingerprint', ''),
                     'reported' if r.get('state') == 'reported' else 'external', r['owner'],
                     r['environment'], r.get('serial'), r.get('completed_on'), r.get('page_result', ''),
                     '原机器历史任务，保留原环境和断点', self.clock(), self.clock()))

    def ingest(self, entries):
        with self.tx() as db:
            for number, account in entries:
                old = db.execute('SELECT state FROM tasks WHERE id=?', (account.task_id,)).fetchone()
                if old and old['state'] != 'pending':
                    continue
                bound = db.execute('SELECT environment FROM tasks WHERE id=?', (account.task_id,)).fetchone()
                if bound and bound['environment']:
                    # A retry always uses the original environment, proxy and credentials.
                    db.execute('UPDATE tasks SET row_number=? WHERE id=?', (number, account.task_id))
                    continue
                payload = self.cipher.seal({'config': account.config, 'email': account.email}, account.task_id)
                db.execute('''INSERT INTO tasks(id,row_number,payload,fingerprint,created,updated)
                    VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET row_number=excluded.row_number,
                    payload=excluded.payload,fingerprint=excluded.fingerprint,updated=excluded.updated''',
                    (account.task_id, number, payload, account.fingerprint, self.clock(), self.clock()))
            self._set(db, 'last_sync', self.clock())
            self._set(db, 'source_error', '')

    def source_error(self, reason):
        with self.tx() as db:
            self._set(db, 'source_error', reason)

    def peek(self, node, limit=3):
        with self.tx() as db:
            settings = self._settings(db)
            return [dict(r) for r in self._candidates(db, node, settings)[:min(3, limit)]]

    def _candidates(self, db, node, settings):
        # Closing an unclosed failed window has priority and does not open a new one.
        return list(db.execute('''SELECT t.*,r.mode AS recovery_mode,r.window_closed,r.phase,r.rounds
            FROM tasks t LEFT JOIN recovery r ON r.task_id=t.id
            WHERE (t.owner IS NULL OR t.owner=?) AND t.payload IS NOT NULL AND (
              (? AND r.phase='waiting' AND r.next_at<=?
                AND t.state IN ('retry_wait','failed','review','close_pending','pending'))
              OR (? AND t.state='pending' AND r.task_id IS NULL AND t.row_number BETWEEN ? AND ?))
            AND NOT EXISTS(SELECT 1 FROM pipeline_environment_locks l WHERE l.parent_id=t.id OR l.environment=t.environment)
            ORDER BY CASE WHEN r.window_closed=0 THEN 0 WHEN r.task_id IS NOT NULL THEN 1 ELSE 2 END,
              r.next_at,t.row_number,t.id''',
            (node, settings['recovery_enabled'], self.clock(), settings['enabled'],
             settings['start_row'] or 0, settings['end_row'] or 0)))

    def claim(self, node, request_id, valid_ids):
        with self.tx() as db:
            previous = list(db.execute('SELECT * FROM tasks WHERE owner=? AND batch_id=? ORDER BY row_number',
                                       (node, request_id)))
            if previous:
                return self._payloads(previous, db)
            settings = self._settings(db)
            worker = db.execute('SELECT * FROM nodes WHERE id=?', (node,)).fetchone()
            if (not (settings['enabled'] or settings['recovery_enabled']) or worker is None or not worker['enabled'] or worker['stop_now']
                    or worker['next_batch'] > self.clock() or self.clock() - worker['heartbeat'] > 30
                    or db.execute("SELECT 1 FROM tasks WHERE owner=? AND state IN ('assigned','running')", (node,)).fetchone()):
                return []
            chosen = []
            blocked = db.execute('''SELECT count(*) FROM recovery r JOIN tasks t ON t.id=r.task_id
                WHERE t.owner=? AND r.window_closed=0''', (node,)).fetchone()[0]
            openings = 0
            for r in self._candidates(db, node, settings):
                if r['id'] not in valid_ids:
                    continue
                closing = r['window_closed'] == 0
                if not closing and openings >= max(0, 3 - blocked):
                    continue
                if not closing:
                    openings += 1
                chosen.append(r)
                if len(chosen) == 3:
                    break
            for r in chosen:
                db.execute("UPDATE tasks SET state='assigned',owner=?,batch_id=?,updated=? WHERE id=?",
                           (node, request_id, self.clock(), r['id']))
                if r['recovery_mode']:
                    db.execute("UPDATE recovery SET phase='running',rounds=rounds+?,close_rounds=close_rounds+? WHERE task_id=?",
                               (int(r['window_closed'] != 0), int(r['window_closed'] == 0), r['id']))
            return self._payloads([db.execute('SELECT * FROM tasks WHERE id=?', (r['id'],)).fetchone() for r in chosen], db)

    def _payloads(self, rows, db):
        result = []
        for r in rows:
            if r['state'] not in ('assigned', 'running'):
                continue
            payload = self.cipher.open(r['payload'], r['id'])
            recovery = db.execute('SELECT * FROM recovery WHERE task_id=?', (r['id'],)).fetchone()
            result.append({'task_id': r['id'], 'row': r['row_number'], 'config': payload['config'],
                           'batch_id': r['batch_id'], 'environment': r['environment'],
                           'recovery_mode': ('close' if recovery['window_closed'] == 0 else recovery['mode']) if recovery else '',
                           'recovery_round': recovery['rounds'] if recovery else 0,
                           'previous_state': recovery['failure_state'] if recovery else '',
                           'serial': r['serial'], 'completed_on': r['completed_on'], 'page_result': r['page_result']})
            ad=db.execute("SELECT account_id FROM ad_account_results WHERE task_id=? AND status='verified' AND environment=?",
                          (r['id'],r['environment'])).fetchone()
            if ad:
                result[-1]['known_ad_account_id']=ad['account_id']
        return result

    def active(self, node):
        with self.tx() as db:
            return self._payloads(db.execute("SELECT * FROM tasks WHERE owner=? AND state IN ('assigned','running') ORDER BY row_number", (node,)), db)

    def update_task(self, node, task, *, environment=None, stage=None, reason=None, serial=None):
        if serial is not None:
            from task_queue.sheet_accounts import serial_number
            serial = serial_number(serial)
        with self.tx() as db:
            r = db.execute('SELECT * FROM tasks WHERE id=? AND owner=?', (task, node)).fetchone()
            if r is None or r['state'] not in ('assigned', 'running'):
                raise ClusterError('任务未分配给当前机器')
            if environment and r['environment'] and r['environment'] != environment:
                raise ClusterError('禁止替换任务原环境')
            if environment and db.execute('SELECT 1 FROM pipeline_environment_locks WHERE environment=?',(environment,)).fetchone():
                raise ClusterError('原环境正由主页或采集队列占用')
            if serial and r['serial'] and str(serial) != str(r['serial']):
                raise ClusterError('浏览器序号与原环境记录不一致')
            db.execute("UPDATE tasks SET state='running',environment=COALESCE(environment,?),stage=COALESCE(?,stage),reason=COALESCE(?,reason),updated=? WHERE id=?",
                       (environment, stage, reason, self.clock(), task))
            if serial is not None:
                db.execute('UPDATE tasks SET serial=? WHERE id=?', (serial, task))

    def result(self, node, task, payload):
        outcome = payload.get('outcome')
        if outcome not in {'completed', 'close_pending', 'failed', 'review', 'interrupted'}:
            raise ClusterError('任务结果无效')
        if outcome in {'completed', 'close_pending'}:
            from task_queue.sheet_accounts import serial_number, completion_date
            serial_number(payload.get('serial'))
            completion_date(payload.get('completed_on'))
        with self.tx() as db:
            r = db.execute('SELECT * FROM tasks WHERE id=? AND owner=?', (task, node)).fetchone()
            if r is None:
                raise ClusterError('任务归属不一致')
            if r['state'] not in {'assigned', 'running'}:
                return  # Lost responses can be safely replayed without re-executing business.
            if payload.get('batch_id') and payload['batch_id'] != r['batch_id']:
                raise ClusterError('结果批次已过期，保留当前批次')
            recovery = db.execute('SELECT * FROM recovery WHERE task_id=?', (task,)).fetchone()
            if payload.get('cleanup_only'):
                if recovery is None or recovery['window_closed'] != 0 or payload.get('environment') != r['environment']:
                    raise ClusterError('关闭结果与原任务不一致')
                closed = payload.get('window_closed') is True
                business_done = recovery['failure_state'] == 'close_pending'
                state = 'reported' if closed and business_done else (
                    'review' if closed else recovery['failure_state'])
                db.execute('UPDATE tasks SET state=?,stage=?,updated=? WHERE id=?',
                           (state, '已完成' if state == 'reported' else '原环境已关闭' if closed else '关闭仍待确认', self.clock(), task))
                db.execute('UPDATE recovery SET window_closed=?,phase=?,next_at=? WHERE task_id=?',
                           (int(closed), 'done' if state == 'reported' else 'manual', 0, task))
                if state == 'reported':
                    db.execute('UPDATE tasks SET payload=NULL WHERE id=?', (task,))
                    db.execute('DELETE FROM pending_closures WHERE task_id=?', (task,))
                return
            env = payload.get('environment') or r['environment']
            if outcome in {'completed', 'close_pending'} and not env:
                raise ClusterError('完成结果缺少原环境')
            if r['environment'] and env != r['environment']:
                raise ClusterError('结果环境与原环境不一致')
            ad = payload.get('ad_account')
            if ad is not None:
                from account_creation.ad_account_id import account_id
                if (not isinstance(ad, dict) or not env or ad.get('status') not in {'verified', 'unavailable', 'reading'}
                        or not isinstance(ad.get('reason', ''), str)
                        or not re.fullmatch(r'[a-z_]{0,80}', ad.get('reason', ''))):
                    raise ClusterError('广告账户结果无效')
                value = account_id(ad.get('account_id')) if ad['status'] == 'verified' else ''
                if ad['status'] != 'verified' and ad.get('account_id'):
                    raise ClusterError('广告账户结果未核实')
                old = db.execute('SELECT * FROM ad_account_results WHERE task_id=?', (task,)).fetchone()
                if old and (old['environment'] != env or old['account_id'] and old['account_id'] != value):
                    raise ClusterError('广告账户结果冲突')
                db.execute('INSERT OR REPLACE INTO ad_account_results VALUES (?,?,?,?,?)',
                           (task, env, ad['status'], value, ad.get('reason', '')))
                if ad['status'] == 'verified' and outcome not in {'completed', 'close_pending'}:
                    db.execute('INSERT OR IGNORE INTO ad_account_writebacks(task_id,account_id) VALUES (?,?)',
                               (task, value))
            state = 'completed' if outcome in {'completed', 'close_pending'} else ('failed' if outcome == 'failed' else 'review')
            if outcome == 'close_pending':
                db.execute('INSERT OR IGNORE INTO pending_closures VALUES (?)', (task,))
            elif outcome == 'completed':
                db.execute('DELETE FROM pending_closures WHERE task_id=?', (task,))
            info = payload.get('recovery')
            if isinstance(info, dict) and outcome != 'completed':
                mode = info.get('mode', 'manual')
                if mode not in {'resume', 'verify', 'manual', 'close'}:
                    raise ClusterError('恢复方式无效')
                rounds = recovery['rounds'] if recovery else 0
                closed = info.get('window_closed')
                if closed not in (True, False, None):
                    raise ClusterError('关闭状态无效')
                phase = 'manual'  # Another round requires an explicit dashboard retry.
                evidence = info.get('evidence', '')
                if evidence and (not isinstance(evidence, str) or len(evidence) != 32 or any(c not in '0123456789abcdef' for c in evidence)):
                    raise ClusterError('证据标识无效')
                note = str(info.get('note', ''))[:300]
                db.execute('''INSERT INTO recovery(task_id,mode,phase,rounds,next_at,window_closed,evidence,note,failure_state)
                    VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET mode=excluded.mode,phase=excluded.phase,
                    next_at=excluded.next_at,window_closed=excluded.window_closed,evidence=excluded.evidence,
                    note=excluded.note,failure_state=excluded.failure_state''',
                    (task, mode, phase, rounds, 0, None if closed is None else int(closed), evidence, note,
                     'close_pending' if outcome == 'close_pending' else state))
                if state != 'completed':
                    state = 'failed' if outcome == 'failed' else 'review'
            elif outcome == 'completed' and recovery:
                db.execute("UPDATE recovery SET phase='done',window_closed=1 WHERE task_id=?", (task,))
            db.execute('''UPDATE tasks SET state=?,environment=?,serial=COALESCE(?,serial),completed_on=COALESCE(?,completed_on),page_result=?,
                reason=?,stage=?,updated=? WHERE id=?''',
                (state, env, payload.get('serial'), payload.get('completed_on'), payload.get('page_result', ''),
                 payload.get('reason', '')[:500], payload.get('stage', '')[:100] or ('已完成' if state == 'completed' else '保留原环境和断点'), self.clock(), task))

    def batch_finished(self, node):
        with self.tx() as db:
            if db.execute("SELECT 1 FROM tasks WHERE owner=? AND state IN ('assigned','running')", (node,)).fetchone():
                raise ClusterError('本批任务尚未全部结束')
            db.execute('UPDATE nodes SET next_batch=? WHERE id=?', (self.clock() + 10, node))

    def retry(self, task):
        return self.retry_many([task])

    def retry_many(self, tasks=None):
        if tasks is not None and (not isinstance(tasks, list) or not 1 <= len(tasks) <= 10000 or any(not isinstance(t, str) for t in tasks)):
            raise ClusterError('请选择要恢复的任务')
        with self.tx() as db:
            rows = list(db.execute("SELECT t.*,r.mode,r.rounds,r.window_closed FROM tasks t LEFT JOIN recovery r ON r.task_id=t.id WHERE t.state IN ('failed','review','close_pending','retry_wait')"))
            queued = skipped = routed = 0
            for r in rows:
                if tasks is not None and r['id'] not in tasks:
                    continue
                personal=db.execute('SELECT personal_complete FROM pipeline_accounts WHERE task_id=?',(r['id'],)).fetchone()
                if personal and personal[0] and r['window_closed'] != 0 and r['state'] != 'close_pending':
                    routed+=1
                    continue
                if not r['owner'] or not r['payload'] or r['mode'] == 'manual' and r['window_closed'] != 0:
                    skipped += 1
                    continue
                mode = r['mode'] or ('close' if r['state'] == 'close_pending' else 'verify')
                db.execute('''INSERT INTO recovery(task_id,mode,phase,next_at,failure_state,window_closed)
                    VALUES (?,?,'waiting',0,?,?) ON CONFLICT(task_id) DO UPDATE SET phase='waiting',next_at=0''',
                    (r['id'], mode, r['state'], 0 if mode == 'close' else r['window_closed']))
                db.execute("UPDATE tasks SET state='pending',stage='等待原机器恢复',batch_id=NULL WHERE id=?", (r['id'],))
                db.execute('UPDATE nodes SET stop_now=0 WHERE id=?', (r['owner'],))
                queued += 1
            if queued:
                self._set(db, 'recovery_enabled', True)
            return {'queued': queued, 'skipped': skipped, 'routed':routed}

    def inventory(self, items, cursors=None):
        with self.tx() as db:
            for item in items:
                old = db.execute('SELECT digest FROM images WHERE kind=? AND filename=?', (item['kind'], item['filename'])).fetchone()
                if old and old['digest'] != item['digest']:
                    raise ClusterError('已登记图片内容变化，保留原分配')
                db.execute('INSERT OR IGNORE INTO images VALUES (?,?,?,?)',
                           (item['kind'], item['filename'], item['digest'], item['position']))
            for kind, filename in (cursors or {}).items():
                db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)', ('cursor_' + kind, json.dumps(filename)))

    def reserve_image(self, node, environment, kind):
        if kind not in {'avatar', 'cover'}:
            raise ClusterError('图片类型无效')
        with self.tx() as db:
            old = db.execute('SELECT filename,digest FROM image_assignments WHERE node=? AND environment=? AND kind=?',
                             (node, environment, kind)).fetchone()
            if old:
                return dict(old)
            if not db.execute("SELECT 1 FROM tasks WHERE owner=? AND environment=? AND state IN ('assigned','running')", (node, environment)).fetchone():
                raise ClusterError('没有当前机器所属的活动环境，禁止分配图片')
            settings = self._settings(db)
            last = settings.get('cursor_' + kind)
            cursor = db.execute('SELECT position FROM images WHERE kind=? AND filename=?', (kind, last)).fetchone()
            position = cursor['position'] if cursor else 0
            selected = db.execute('SELECT * FROM images WHERE kind=? AND position>? ORDER BY position LIMIT 1', (kind, position)).fetchone()
            if selected is None:
                selected = db.execute('SELECT * FROM images WHERE kind=? ORDER BY position LIMIT 1', (kind,)).fetchone()
            if selected is None:
                raise ClusterError('图片目录为空')
            db.execute('INSERT INTO image_assignments VALUES (?,?,?,?,?,?)',
                       (node, environment, kind, selected['filename'], selected['digest'], self.clock()))
            self._set(db, 'cursor_' + kind, selected['filename'])
            return {'filename': selected['filename'], 'digest': selected['digest']}

    def snapshot(self, page=1, filter='all'):
        if type(page) is not int or page < 1 or filter not in {'all', 'active', 'done', 'failures', 'manual', 'recovery'}:
            raise ClusterError('分页或筛选参数无效')
        with self.tx() as db:
            nodes = [{**dict(r), 'details': json.loads(r['details']),
                      'online': self.clock() - r['heartbeat'] < 30} for r in db.execute('SELECT * FROM nodes ORDER BY id')]
            where = {'all': '1=1', 'active': "t.state NOT IN ('reported','external')",
                     'done': "t.state IN ('reported','completed','close_pending')",
                     'failures': "t.state IN ('failed','review','close_pending','retry_wait')",
                     'manual': "r.phase='manual'", 'recovery': "r.phase IN ('waiting','running')"}[filter]
            total = db.execute('SELECT count(*) FROM tasks t LEFT JOIN recovery r ON r.task_id=t.id WHERE ' + where).fetchone()[0]
            pages = max(1, (total + 499) // 500)
            page = min(page, pages)
            tasks = [dict(r) for r in db.execute('''SELECT t.id,row_number,state,owner,environment,serial,stage,reason,
                completed_on,page_result,updated,r.mode AS recovery_mode,r.phase AS recovery_phase,
                r.rounds AS recovery_rounds,r.next_at AS next_retry,r.window_closed,r.evidence,r.note AS recovery_note,
                COALESCE((SELECT personal_complete FROM pipeline_accounts a WHERE a.task_id=t.id),0) AS personal_complete
                FROM tasks t LEFT JOIN recovery r ON r.task_id=t.id WHERE ''' + where +
                ' ORDER BY updated DESC,t.id LIMIT 500 OFFSET ?', ((page - 1) * 500,))]
            events = [{**dict(r), 'details': json.loads(r['details'])} for r in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 100')]
            return {'settings': self._settings(db), 'nodes': nodes, 'tasks': tasks, 'events': events,
                    'pagination': {'page': page, 'pages': pages, 'page_size': 500, 'total': total, 'filter': filter},
                    'recovery_counts': dict(db.execute('SELECT phase,count(*) FROM recovery GROUP BY phase')),
                    'automatic_recovery': False, 'recovery_limit': None, 'recovery_delay_seconds': 0,
                    'counts': dict(db.execute('SELECT state,count(*) FROM tasks GROUP BY state')),
                    'personal_completed':db.execute("SELECT count(*) FROM tasks t WHERE state IN ('reported','completed','close_pending') OR EXISTS(SELECT 1 FROM pipeline_accounts a WHERE a.task_id=t.id AND a.personal_complete=1)").fetchone()[0],
                    'per_node_limit': 3, 'total_limit': 9, 'retry_seconds': 15, 'batch_pause_seconds': 10}
