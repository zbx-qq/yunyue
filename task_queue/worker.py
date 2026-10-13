"""装配队列、邀请执行器及结果回传；一次启动一个消费者。"""
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from shared.paths import PROJECT_ROOT
from shared.runtime import LOGGER
from shared.logging_support import setup_logging
from task_queue.store import (DEFAULT_DB, QueueWorker, WorkerLock, connection, finish_task,
                              import_legacy_results, prepare_database, recover_interrupted)
from task_queue.reporting import deliver_result
from invitation.worker import execute_task, KEEP_BROWSER_OPEN
from shared.environment_lock import environment_locks, EnvironmentInUse
from shared.task_parameters import task_environment_ids
from shared.errors import TaskDeferred


def execute_task_with_locks(task, before_confirm, on_outcome):
    try:
        with environment_locks(task_environment_ids(task)):
            return execute_task(task, before_confirm, on_outcome)
    except EnvironmentInUse:
        raise TaskDeferred('环境由其他业务使用，审批延后重试') from None

def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="仅处理一个消费周期；默认持续等待推送队列")
    parser.add_argument("--db-file", type=Path, default=DEFAULT_DB)
    parser.add_argument("--list", action="store_true", help="查看最近 100 条任务状态")
    parser.add_argument("--resolve-task", type=int, help="人工核查后确认 needs_review 任务的业务 ID")
    parser.add_argument("--status", choices=("1", "2"), help="人工确认 1 成功或 2 失败")
    parser.add_argument("--remark", default="", help="人工确认失败的原因")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    args = parser.parse_args()
    if args.resolve_task is not None and (args.status is None or (args.status == "2" and not args.remark.strip())):
        parser.error("人工核查需要 --status；确认失败时还需要 --remark")
    setup_logging(args.log_level)
    try:
        prepare_database(args.db_file)
        if args.list:
            with connection(args.db_file) as db:
                rows = db.execute("SELECT task_id,status,phase,retry_count,retry_next_at,report_status,remark FROM approval_tasks ORDER BY queue_id DESC LIMIT 100").fetchall()
            for row in rows:
                print(json.dumps(dict(row), ensure_ascii=False))
            return 0
        if args.resolve_task is not None:
            with connection(args.db_file) as db:
                row = db.execute("SELECT queue_id FROM approval_tasks WHERE task_id=? AND status='needs_review'", (args.resolve_task,)).fetchone()
            if row is None:
                raise ValueError("未找到该任务，或任务不处于 needs_review 状态")
            finish_task(args.db_file, row["queue_id"], args.status, args.remark, expected="needs_review")
            LOGGER.info("任务 %s 已人工确认，等待结果回传", args.resolve_task)
            return 0
        with WorkerLock(args.db_file):
            imported = import_legacy_results(args.db_file, PROJECT_ROOT / "work" / "approval_results.json")
            interrupted = recover_interrupted(args.db_file)
            runtime = {"pid": os.getpid(), "service": "approval_queue_worker", "database": str(args.db_file)}
            runtime_path = args.db_file.parent / "worker-runtime.json"
            runtime_path.write_text(json.dumps(runtime, indent=2), encoding="utf-8")
            LOGGER.info("队列消费者启动：数据库=%s 旧结果迁移=%s 中断待核查=%s", args.db_file, imported, interrupted)
            LOGGER.info("任务结束保留浏览器窗口：%s", KEEP_BROWSER_OPEN)
            worker = QueueWorker(args.db_file, execute_task_with_locks, deliver_result, LOGGER)
            while True:
                worked = worker.step()
                if args.once:
                    return 0
                if not worked:
                    time.sleep(1)
    except KeyboardInterrupt:
        LOGGER.info("审批消费者已停止，未处理任务保留在 SQLite 中")
        return 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        LOGGER.exception("审批消费者停止，请检查数据库、状态或重复启动")
        return 1
    finally:
        LOGGER.info("程序结束")


if __name__ == "__main__":
    raise SystemExit(main())
