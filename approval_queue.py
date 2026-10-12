"""SQLite 持久化审批队列；接收进程和单个后台消费者共用。"""

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent / "work" / "webhook" / "messages.sqlite3"


class TaskValidationError(ValueError):
    pass


class TaskConflict(ValueError):
    pass


class ReviewRequired(RuntimeError):
    """页面、账号验证或审批结果需要人工确认，不能自动重复提交。"""


class RetryableTaskError(RuntimeError):
    """最终审批提交前的暂时连接/加载故障，可以延后重试。"""


class ExecutionTask(dict):
    """运行进度通过属性传递，不混入推送原文或任务去重参数。"""


MAX_DELAYED_RETRIES = 2
TASK_RETRY_DELAY = 120


def now_text():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")


def task_id(value):
    if isinstance(value, bool) or value is None:
        raise TaskValidationError("任务 id 必须为正整数")
    text = str(value).strip()
    if len(text) > 19 or not text.isascii() or not text.isdecimal() or not 0 < int(text) <= 9223372036854775807:
        raise TaskValidationError("任务 id 必须为 SQLite 可保存的正整数")
    return int(text)


def task_environment_ids(raw):
    """新格式按数组顺序尝试；兼容旧任务中的单个环境。"""
    if "environment_ids" in raw:
        if "environment_id" in raw:
            raise TaskValidationError("environment_ids 和 environment_id 不能同时提供")
        values = raw["environment_ids"]
        if not isinstance(values, list) or not values:
            raise TaskValidationError("environment_ids 必须是非空环境 ID 数组")
        if len(values) > 100:
            raise TaskValidationError("每条任务最多提供 100 个 environment_ids")
    else:
        values = [raw.get("environment_id")]
    result = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            field = "environment_ids 中每个环境 ID" if "environment_ids" in raw else "environment_id"
            raise TaskValidationError(f"{field}必须是非空字符串")
        environment = value.strip()
        if environment not in result:
            result.append(environment)
    return result


def extract_tasks(payload):
    # 明确标记的连通性检查只保存消息，不创建审批任务。
    if payload.get("event") == "connectivity_test":
        return []
    data = payload["data"]
    containers = [key for key in ("items", "list") if key in data]
    if containers:
        if len(containers) != 1 or "id" in data:
            raise TaskValidationError("批量任务使用 data.items 或 data.list，不能混用")
        raw_tasks = data[containers[0]]
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise TaskValidationError("批量任务必须是非空数组")
    else:
        raw_tasks = [data]
    if len(raw_tasks) > 1000:
        raise TaskValidationError("每次推送最多 1000 个任务")
    tasks, ids = [], set()
    for raw in raw_tasks:
        if not isinstance(raw, dict):
            raise TaskValidationError("每条任务必须是 JSON 对象")
        normalized = dict(raw)
        normalized["id"] = task_id(raw.get("id"))
        try:
            environments = task_environment_ids(raw)
        except TaskValidationError as exc:
            raise TaskValidationError(f"任务 {normalized['id']} 的 {exc}") from exc
        if "environment_ids" in raw:
            normalized["environment_ids"] = environments
        else:
            normalized["environment_id"] = environments[0]
        email = raw.get("temp_email")
        if not isinstance(email, str) or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email.strip()):
            raise TaskValidationError(f"任务 {normalized['id']} 的 temp_email 必须为有效目标邮箱")
        normalized["temp_email"] = email.strip().lower()
        business = raw.get("bm_code")
        business = str(business).strip() if business is not None and not isinstance(business, bool) else ""
        if len(business) > 32 or not business.isascii() or not business.isdecimal() or int(business) <= 0:
            raise TaskValidationError(f"任务 {normalized['id']} 的 bm_code 必须为正整数形式的业务 ID")
        normalized["bm_code"] = business
        if normalized["id"] in ids:
            raise TaskValidationError(f"同一批次包含重复任务 id={normalized['id']}")
        ids.add(normalized["id"])
        tasks.append(normalized)
    return tasks


def canonical_task(task):
    return json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def task_signature(task):
    normalized = dict(task)
    normalized["environment_ids"] = task_environment_ids(task)
    normalized.pop("environment_id", None)
    return canonical_task(normalized)


def initialize_queue(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS approval_tasks (
            queue_id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL UNIQUE,
            request_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','processing','success','failed','needs_review')),
            phase TEXT NOT NULL DEFAULT 'not_started',
            result_status TEXT CHECK(result_status IN ('1','2')),
            remark TEXT NOT NULL DEFAULT '',
            report_status TEXT NOT NULL DEFAULT 'not_ready' CHECK(report_status IN ('not_ready','pending','reported')),
            report_attempts INTEGER NOT NULL DEFAULT 0,
            report_next_at REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS approval_pending ON approval_tasks(status,queue_id)")
    connection.execute("CREATE INDEX IF NOT EXISTS approval_reports ON approval_tasks(report_status,report_next_at)")
    existing = {row[1] for row in connection.execute('PRAGMA table_info(approval_tasks)')}
    for name, definition in (
        ('retry_count', 'INTEGER NOT NULL DEFAULT 0'),
        ('retry_next_at', 'REAL NOT NULL DEFAULT 0'),
        ('execution_state', "TEXT NOT NULL DEFAULT '{}'"),
    ):
        if name not in existing:
            connection.execute(f'ALTER TABLE approval_tasks ADD COLUMN {name} {definition}')
    connection.execute('CREATE INDEX IF NOT EXISTS approval_retry_due ON approval_tasks(status,retry_next_at,queue_id)')


@contextmanager
def connection(db_file):
    db = sqlite3.connect(db_file, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA synchronous=FULL")
    try:
        with db:
            yield db
    finally:
        db.close()


def prepare_database(db_file):
    Path(db_file).parent.mkdir(parents=True, exist_ok=True)
    with connection(db_file) as db:
        db.execute("PRAGMA journal_mode=WAL")
        initialize_queue(db)


def enqueue_tasks(db, request_id, tasks):
    """使用消息保存的同一个事务，任何冲突都会回滚整条推送。"""
    queued = 0
    timestamp = now_text()
    for task in tasks:
        encoded = canonical_task(task)
        existing = db.execute("SELECT payload,phase FROM approval_tasks WHERE task_id=?", (task["id"],)).fetchone()
        if existing is not None:
            if existing[1] != "legacy" and task_signature(json.loads(existing[0])) != task_signature(task):
                raise TaskConflict(f"任务 id={task['id']} 已存在且业务参数不同，请核查任务 ID")
            continue
        db.execute("""INSERT INTO approval_tasks
            (task_id,request_id,payload,status,created_at,updated_at)
            VALUES (?,?,?,'pending',?,?)""", (task["id"], request_id, encoded, timestamp, timestamp))
        queued += 1
    return queued


def import_legacy_results(db_file, path):
    """旧结果只迁移去重/回传状态；历史接收消息不回填审批任务。"""
    path = Path(path)
    if not path.exists():
        return 0
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("results"), dict):
        raise ValueError("旧审批结果文件格式异常，停止迁移")
    timestamp, count = now_text(), 0
    with connection(db_file) as db:
        for key, result in state["results"].items():
            if not isinstance(result, dict):
                raise ValueError("旧审批结果记录格式异常")
            identifier = task_id(result.get("id"))
            if str(identifier) != key or result.get("status") not in ("1", "2") or not isinstance(result.get("remark"), str) or not isinstance(result.get("reported"), bool):
                raise ValueError("旧审批结果记录字段异常")
            count += db.execute("""INSERT OR IGNORE INTO approval_tasks
                (task_id,request_id,payload,status,phase,result_status,remark,report_status,created_at,updated_at)
                VALUES (?,?,?,?,'legacy',?,?,?,?,?)""",
                (identifier, f"legacy:{identifier}", canonical_task({"id": identifier}),
                 "success" if result["status"] == "1" else "failed", result["status"],
                 "" if result["status"] == "1" else result["remark"],
                 "reported" if result["reported"] else "pending", timestamp, timestamp)).rowcount
    return count


def recover_interrupted(db_file):
    with connection(db_file) as db:
        return db.execute("""UPDATE approval_tasks SET status='needs_review',
            remark='消费者异常退出，审批可能已提交，请人工核查后确认结果',updated_at=?
            WHERE status='processing'""", (now_text(),)).rowcount


def claim_next(db_file):
    with connection(db_file) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM approval_tasks WHERE status='pending' AND retry_next_at<=? ORDER BY queue_id LIMIT 1",
                         (time.time(),)).fetchone()
        if row is None:
            return None
        db.execute("UPDATE approval_tasks SET status='processing',phase='started',updated_at=? WHERE queue_id=?",
                   (now_text(), row["queue_id"]))
        return dict(row)


def get_task(db_file, queue_id):
    with connection(db_file) as db:
        row = db.execute("SELECT * FROM approval_tasks WHERE queue_id=?", (queue_id,)).fetchone()
        return dict(row) if row else None


def confirmation_started(db_file, queue_id):
    with connection(db_file) as db:
        changed = db.execute("UPDATE approval_tasks SET phase='confirming',updated_at=? WHERE queue_id=? AND status='processing'",
                             (now_text(), queue_id)).rowcount
        if changed != 1:
            raise RuntimeError("审批任务状态已变化，停止提交 Approve")


def save_execution_state(db_file, queue_id, state):
    encoded = json.dumps(state, ensure_ascii=False, allow_nan=False)
    with connection(db_file) as db:
        changed = db.execute("UPDATE approval_tasks SET execution_state=?,updated_at=? WHERE queue_id=? AND status='processing'",
                             (encoded, now_text(), queue_id)).rowcount
        if changed != 1:
            raise RuntimeError('运行进度保存失败，停止继续执行')


def defer_task(db_file, queue_id, reason):
    with connection(db_file) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT status,phase,retry_count FROM approval_tasks WHERE queue_id=?', (queue_id,)).fetchone()
        if row['status'] != 'processing' or row['phase'] == 'confirming':
            raise RuntimeError('任务已提交最终审批或状态改变，禁止重新入队')
        if row['retry_count'] >= MAX_DELAYED_RETRIES:
            return False
        db.execute("""UPDATE approval_tasks SET status='pending',phase='not_started',result_status=NULL,
            report_status='not_ready',retry_count=retry_count+1,retry_next_at=?,remark=?,updated_at=?
            WHERE queue_id=?""", (time.time() + TASK_RETRY_DELAY, reason, now_text(), queue_id))
        return True


def finish_task(db_file, queue_id, status, remark="", expected="processing"):
    if status not in ("1", "2"):
        raise ValueError("审批结果只能为 1 或 2")
    with connection(db_file) as db:
        changed = db.execute("""UPDATE approval_tasks SET status=?,result_status=?,remark=?,
            report_status='pending',report_next_at=0,updated_at=? WHERE queue_id=? AND status=?""",
            ("success" if status == "1" else "failed", status, "" if status == "1" else remark,
             now_text(), queue_id, expected)).rowcount
        if changed != 1:
            raise RuntimeError("审批结果未写入：任务状态已变化")


def require_review(db_file, queue_id, reason):
    with connection(db_file) as db:
        db.execute("UPDATE approval_tasks SET status='needs_review',remark=?,updated_at=? WHERE queue_id=? AND status='processing'",
                   (reason, now_text(), queue_id))


def next_report(db_file):
    with connection(db_file) as db:
        row = db.execute("""SELECT * FROM approval_tasks WHERE report_status='pending'
            AND report_next_at<=? ORDER BY report_next_at,queue_id LIMIT 1""", (time.time(),)).fetchone()
        return dict(row) if row else None


def report_succeeded(db_file, queue_id):
    with connection(db_file) as db:
        db.execute("UPDATE approval_tasks SET report_status='reported',updated_at=? WHERE queue_id=? AND report_status='pending'",
                   (now_text(), queue_id))


def report_failed(db_file, queue_id):
    with connection(db_file) as db:
        row = db.execute("SELECT report_attempts FROM approval_tasks WHERE queue_id=?", (queue_id,)).fetchone()
        attempts = row[0] + 1
        delay = (2, 5, 10, 30, 120)[min(attempts - 1, 4)]
        db.execute("UPDATE approval_tasks SET report_attempts=?,report_next_at=?,updated_at=? WHERE queue_id=?",
                   (attempts, time.time() + delay, now_text(), queue_id))


class WorkerLock:
    """进程退出时操作系统释放锁，阻止两个消费者同时操作浏览器。"""
    def __init__(self, db_file):
        self.path = Path(db_file).with_suffix(".worker.lock")
        self.stream = None

    def __enter__(self):
        self.stream = self.path.open("a+b")
        if self.stream.tell() == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            import os
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            raise RuntimeError("已有审批消费者运行，不能重复启动") from exc
        return self

    def __exit__(self, *_):
        self.stream.close()


class QueueWorker:
    def __init__(self, db_file, execute, report, logger):
        self.db_file, self.execute, self.report, self.logger = db_file, execute, report, logger

    def deliver(self, row):
        try:
            self.report(row["task_id"], row["result_status"], row["remark"])
        except Exception as exc:
            report_failed(self.db_file, row["queue_id"])
            self.logger.exception("任务 %s 结果回传失败：原因=%s；审批结果 status=%s，将单独重试回传",
                                  row["task_id"], str(exc), row["result_status"])
        else:
            report_succeeded(self.db_file, row["queue_id"])
            self.logger.info("任务 %s 结果回传成功", row["task_id"])

    def step(self):
        worked = False
        report = next_report(self.db_file)
        if report:
            self.deliver(report)
            worked = True
        row = claim_next(self.db_file)
        if not row:
            return worked
        self.logger.info("出队任务 %s，request_id=%s", row["task_id"], row["request_id"])
        self.logger.info('任务 %s 执行第 %s/3 轮，运行限制从数据库恢复', row['task_id'], row['retry_count'] + 1)
        identifier = row["queue_id"]
        try:
            task = ExecutionTask(json.loads(row['payload']))
            task.execution_state = json.loads(row['execution_state'])
            task.save_execution_state = lambda state: save_execution_state(self.db_file, identifier, state)
            self.execute(task,
                         lambda: confirmation_started(self.db_file, identifier),
                         lambda status, remark="": finish_task(self.db_file, identifier, status, remark))
        except Exception as exc:
            current = get_task(self.db_file, identifier)
            if current["status"] == "processing":
                if current["phase"] == "confirming":
                    require_review(self.db_file, identifier, f"最终审批提交结果不确定，请人工核查：{exc}")
                elif isinstance(exc, ReviewRequired):
                    require_review(self.db_file, identifier, str(exc))
                elif isinstance(exc, RetryableTaskError) and defer_task(self.db_file, identifier, str(exc)):
                    self.logger.warning('任务 %s 连接或加载异常，已延后 %s 秒重试：%s', row['task_id'], TASK_RETRY_DELAY, str(exc))
                else:
                    reason = f'连接或加载重试次数已耗尽：{exc}' if isinstance(exc, RetryableTaskError) else str(exc)
                    finish_task(self.db_file, identifier, "2", reason)
            self.logger.exception("任务 %s 执行异常", row["task_id"])
        current = get_task(self.db_file, identifier)
        if current["status"] == "processing":
            require_review(self.db_file, identifier, "执行器未记录审批结果，请人工核查")
            current = get_task(self.db_file, identifier)
        if current["status"] == "failed":
            self.logger.error("任务 %s 审批失败：status=2；失败原因=%s", current["task_id"], current["remark"])
        elif current["status"] == "needs_review":
            self.logger.error("任务 %s 待核查：原因=%s", current["task_id"], current["remark"])
        elif current["status"] == "success":
            self.logger.info("任务 %s 审批成功：status=1", current["task_id"])
        if current["report_status"] == "pending":
            self.deliver(current)
        return True
