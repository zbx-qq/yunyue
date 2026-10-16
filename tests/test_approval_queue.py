import base64
import json
import logging
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from approval_queue import (QueueWorker, ReviewRequired, RetryableTaskError, WorkerLock, claim_next, connection,
                            confirmation_started, finish_task, get_task,
                            import_legacy_results, recover_interrupted, prepare_database)
from webhook_server import create_app
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


class ApprovalQueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.db = self.folder / "messages.sqlite3"
        self.token = "test-token-01234567890123456789012345"
        (self.folder / "调用密钥.txt").write_text(self.token, encoding="utf-8")
        (self.folder / "服务配置.json").write_text(json.dumps({
            "tunnel_provider": "cloudflare", "public_base_url": "https://queue.example.test",
            "ip_whitelist_enabled": False, "approval_queue_enabled": True}), encoding="utf-8")
        self.app = create_app(self.folder, self.db)
        self.headers = {"Host": "queue.example.test", "CF-Connecting-IP": "203.0.113.10",
                        "Authorization": "Bearer " + self.token}
        self.logger = logging.getLogger("queue-tests")
        self.logger.handlers = [logging.NullHandler()]
        self.logger.propagate = False

    def tearDown(self):
        self.temporary.cleanup()

    def task(self, identifier=230):
        return {"id": identifier, "environment_id": "test-environment", "bm_code": "1157389383522590", "temp_email": "target@example.test"}

    def push(self, request_id="push-1", data=None, event="message"):
        return self.app.test_client().post("/api/push", json={
            "request_id": request_id, "event": event,
            "data": self.task() if data is None else data}, headers=self.headers)

    def counts(self):
        with connection(self.db) as db:
            return (db.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                    db.execute("SELECT COUNT(*) FROM approval_tasks").fetchone()[0])

    def test_atomic_receive_queue_and_duplicate_ids(self):
        first = self.push()
        duplicate_message = self.push()
        duplicate_task = self.push("new-message-same-task")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json["queued_count"], 1)
        self.assertTrue(duplicate_message.json["duplicate"])
        self.assertEqual(duplicate_message.json["queued_count"], 0)
        self.assertEqual(duplicate_task.json["queued_count"], 0)
        self.assertEqual(duplicate_task.json["duplicate_task_count"], 1)
        self.assertEqual(self.counts(), (2, 1))

    def test_batch_formats(self):
        for index, key in enumerate(["items", "list"]):
            result = self.push(f"batch-{index}", {key: [self.task(index * 2 + 1), self.task(index * 2 + 2)]})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json["queued_count"], 2)
        self.assertEqual(self.counts(), (2, 4))

    def test_environment_array_is_one_task_preserves_order_and_deduplicates(self):
        task=self.task()
        task.pop("environment_id")
        task["environment_ids"]=[" env-2 ","env-1","env-2"]
        response=self.push(data=task)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json["queued_count"],1)
        queued=claim_next(self.db)
        self.assertEqual(json.loads(queued["payload"])["environment_ids"],["env-2","env-1"])
        self.assertEqual(self.counts(),(1,1))

    def test_legacy_and_single_element_array_deduplicate_same_business_task(self):
        self.push()
        task=self.task()
        task["environment_ids"]=[task.pop("environment_id")]
        response=self.push("same-task-new-field",task)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json["queued_count"],0)
        self.assertEqual(self.counts(),(2,1))

    def test_environment_array_reordering_conflicts_with_existing_task(self):
        task=self.task()
        task.pop("environment_id")
        task["environment_ids"]=["env-1","env-2"]
        self.push(data=task)
        response=self.push("reordered",{**task,"environment_ids":["env-2","env-1"]})
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.counts(),(1,1))

    def test_invalid_environment_arrays_roll_back_message_and_whole_batch(self):
        task=self.task()
        task.pop("environment_id")
        for environments in ([],None,"env-1",["env-1", ""],["env-1",None],[123], ["env-1"]*101):
            with self.subTest(environments=environments):
                bad={**task,"id":2,"environment_ids":environments}
                response=self.push(data={"items":[self.task(1),bad]})
                self.assertEqual(response.status_code,400)
                self.assertEqual(self.counts(),(0,0))
        self.assertEqual(self.push(data={**self.task(),"environment_ids":["env-1"]}).status_code,400)

    def test_encrypted_batch_is_decoded_queued_and_consumed(self):
        key, iv = b"0123456789abcdef0123456789abcdef", bytes(range(12))
        (self.folder / "AES密钥.txt").write_bytes(key)
        tasks=[self.task(1),self.task(2)]
        tasks[1].pop('environment_id')
        tasks[1]['environment_ids']=['first-environment','second-environment']
        payload = {"request_id": "encrypted-batch", "event": "message",
                   "data": {"items": tasks}}
        encryptor = Cipher(algorithms.AES(key), modes.GCM(iv)).encryptor()
        encryptor.authenticate_additional_data(b"")
        ciphertext = encryptor.update(json.dumps(payload).encode()) + encryptor.finalize()
        encoded = base64.b64encode(iv + ciphertext + encryptor.tag).decode()
        response = self.app.test_client().post("/api/push", json={"data": encoded}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["queued_count"], 2)
        executed = []
        def execute(task, confirming, outcome):
            executed.append(task)
            confirming()
            outcome("1", "")
        worker = QueueWorker(self.db, execute, lambda *_: None, self.logger)
        worker.step()
        worker.step()
        self.assertEqual(executed, tasks)

    def test_multienvironment_worker_persists_one_success_and_reports_once(self):
        import automation
        task=self.task()
        task.pop('environment_id')
        task['environment_ids']=['env-1','env-2','env-3']
        self.assertEqual(self.push(data=task).status_code,200)
        attempted,reports=[],[]
        def environment(playwright,task,env,confirm,outcome,**kwargs):
            attempted.append(env)
            if env=='env-1': return 'no_match'
            confirm()
            outcome('1','')
            return 'completed'
        with patch.object(automation,'sync_playwright'), patch.object(automation,'execute_environment',side_effect=environment):
            worker=QueueWorker(self.db,automation.execute_task,lambda *args:reports.append(args),self.logger)
            worker.step()
            self.assertFalse(worker.step())
        self.assertEqual(attempted,['env-1','env-2'])
        self.assertEqual(reports,[(230,'1','')])
        self.assertEqual(self.counts(),(1,1))
        with connection(self.db) as db:
            row=db.execute('SELECT status,report_status FROM approval_tasks').fetchone()
        self.assertEqual(tuple(row),('success','reported'))

    def test_invalid_batch_does_not_save_any_message_or_task(self):
        bad = {**self.task(2), "environment_id": ""}
        for data in [{"items": [self.task(1), bad]}, {"items": [self.task(1), self.task(1)]},
                     {"items": []}, {"items": {}, "list": []}, self.task(True),
                     {**self.task(), "bm_code": "bad"}, {**self.task(), "bm_code": "9" * 5000},
                     self.task("9" * 5000), self.task(9223372036854775808),
                     {**self.task(), "temp_email": ""}, {**self.task(), "temp_email": "not-an-email"},
                     {"text": "missing task fields"}]:
            response = self.push(data=data)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], "invalid_task")
        self.assertEqual(self.counts(), (0, 0))

    def test_conflicting_task_rolls_back_whole_batch_and_message(self):
        self.push()
        conflict = {**self.task(), "bm_code": "999"}
        response = self.push("conflicting-batch", {"items": [self.task(2), conflict]})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["code"], "task_id_conflict")
        self.assertEqual(self.counts(), (1, 1))

    def test_connectivity_test_does_not_enqueue(self):
        response = self.push(data={"test": True}, event="connectivity_test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["queued_count"], 0)
        self.assertEqual(self.counts(), (1, 0))

    def test_historical_messages_are_not_backfilled(self):
        self.push(event="connectivity_test")
        create_app(self.folder, self.db)
        self.assertIsNone(claim_next(self.db))

    def test_consumer_order_and_results(self):
        self.push(data={"items": [self.task(99), self.task(1)]})
        executed, reports = [], []
        def execute(task, confirming, outcome):
            executed.append(task["id"])
            confirming()
            outcome("1", "")
        worker = QueueWorker(self.db, execute, lambda *args: reports.append(args), self.logger)
        self.assertTrue(worker.step())
        self.assertTrue(worker.step())
        self.assertFalse(worker.step())
        self.assertEqual(executed, [99, 1])
        self.assertEqual(reports, [(99, "1", ""), (1, "1", "")])
        with connection(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM approval_tasks WHERE status='success' AND report_status='reported'").fetchone()[0], 2)

    def test_receiver_not_blocked_by_busy_consumer(self):
        self.push()
        running, release = threading.Event(), threading.Event()
        def execute(task, confirming, outcome):
            running.set()
            if not release.wait(10):
                raise RuntimeError("test consumer timeout")
            confirming()
            outcome("1", "")
        worker = QueueWorker(self.db, execute, lambda *_: None, self.logger)
        with ThreadPoolExecutor(max_workers=8) as pool:
            consumer = pool.submit(worker.step)
            try:
                self.assertTrue(running.wait(5))
                responses = list(pool.map(lambda index: self.push(f"parallel-{index}", self.task(index)), range(1, 21)))
                self.assertTrue(all(response.status_code == 200 for response in responses))
                self.assertEqual(self.counts(), (21, 21))
            finally:
                release.set()
                consumer.result(timeout=5)

    def test_pending_survives_restart_but_processing_requires_review(self):
        self.push(data={"items": [self.task(1), self.task(2)]})
        interrupted = claim_next(self.db)
        confirmation_started(self.db, interrupted["queue_id"])
        self.assertEqual(recover_interrupted(self.db), 1)
        self.assertEqual(get_task(self.db, interrupted["queue_id"])["status"], "needs_review")
        self.assertEqual(claim_next(self.db)["task_id"], 2)
        self.assertIsNone(claim_next(self.db))

    def test_exception_before_confirm_reports_failure(self):
        self.push()
        reports = []
        def execute(*_):
            raise ValueError("browser start failed")
        QueueWorker(self.db, execute, lambda *args: reports.append(args), self.logger).step()
        self.assertEqual(reports, [(230, "2", "browser start failed")])

    def test_failure_without_exception_logs_persisted_reason(self):
        self.push()
        reason="未找到匹配 Removed-user 类型和 temp_email 的待审核请求"
        def execute(task, confirming, outcome):
            outcome("2",reason)
        with self.assertLogs(self.logger,level="INFO") as captured:
            QueueWorker(self.db,execute,lambda *_: None,self.logger).step()
        logs='\n'.join(captured.output)
        self.assertIn('任务 230 审批失败：status=2；失败原因='+reason,logs)

    def test_preconfirmation_review_reports_failure_and_retains_diagnostic_reason(self):
        self.push()
        reason="2FA 提交后没有得到明确结果，不继续尝试其他候选"
        def execute(*_):
            raise ReviewRequired(reason)
        reports=[]
        with self.assertLogs(self.logger,level="INFO") as captured:
            QueueWorker(self.db,execute,lambda *args: reports.append(args),self.logger).step()
        self.assertEqual(reports, [(230, '2', '需人工检查')])
        self.assertIn(reason,'\n'.join(captured.output))
        with connection(self.db) as db:
            row=db.execute('SELECT * FROM approval_tasks').fetchone()
        self.assertEqual((row['status'],row['remark'],row['report_status']),('failed',reason,'reported'))
        self.assertTrue(json.loads(row['execution_state'])['manual_check_required'])

    def test_exception_after_confirm_requires_review_without_callback(self):
        self.push()
        reports = []
        def execute(task, confirming, outcome):
            confirming()
            raise TimeoutError("confirm response lost")
        QueueWorker(self.db, execute, lambda *args: reports.append(args), self.logger).step()
        with connection(self.db) as db:
            row = db.execute("SELECT * FROM approval_tasks").fetchone()
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(reports, [])
        finish_task(self.db, row["queue_id"], "1", expected="needs_review")
        QueueWorker(self.db, lambda *_: self.fail("must not execute twice"), lambda *args: reports.append(args), self.logger).step()
        self.assertEqual(reports, [(230, "1", "")])

    def test_unknown_authentication_before_confirm_reports_manual_check_failure(self):
        self.push()
        reports = []
        def execute(*_):
            raise ReviewRequired("Unknown verification screen")
        QueueWorker(self.db, execute, lambda *args: reports.append(args), self.logger).step()
        with connection(self.db) as db:
            row = db.execute("SELECT * FROM approval_tasks").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["report_status"], "reported")
        self.assertEqual(reports, [(230, '2', '需人工检查')])

    def test_manual_check_failure_callback_retry_preserves_original_reason_and_does_not_execute(self):
        self.push()
        reason='无法进入 Needs review，请检查登录或验证页面；诊断信息：fixture-path'
        def execute(task, confirm, outcome):
            task.save_execution_state({'otp_attempts': 1})
            raise ReviewRequired(reason)
        def report(*args):
            self.assertEqual(args, (230, '2', '需人工检查'))
            raise TimeoutError('fixture-callback-timeout')
        QueueWorker(self.db,execute,report,self.logger).step()
        with connection(self.db) as db:
            row=db.execute('SELECT * FROM approval_tasks').fetchone()
            self.assertEqual((row['status'],row['remark'],row['report_status']),('failed',reason,'pending'))
            self.assertEqual(json.loads(row['execution_state']),{'otp_attempts':1,'manual_check_required':True})
            db.execute('UPDATE approval_tasks SET report_next_at=0')
        self.assertEqual(recover_interrupted(self.db),0)
        reports=[]
        QueueWorker(self.db,lambda *_:self.fail('must not execute twice'),lambda *args:reports.append(args),self.logger).step()
        self.assertEqual(reports,[(230,'2','需人工检查')])

    def test_historical_manual_failure_conversion_refuses_submitted_or_terminal_tasks(self):
        from task_queue.store import fail_for_manual_check
        self.push()
        row=claim_next(self.db)
        require_reason='fixture-unavailable'
        with connection(self.db) as db:
            db.execute("UPDATE approval_tasks SET status='needs_review',remark=?",(require_reason,))
        fail_for_manual_check(self.db,row['queue_id'],require_reason,expected='needs_review')
        with self.assertRaises(RuntimeError):
            fail_for_manual_check(self.db,row['queue_id'],require_reason,expected='needs_review')
        self.push(request_id='fixture-confirming',data=self.task(231))
        submitted=claim_next(self.db)
        confirmation_started(self.db,submitted['queue_id'])
        with connection(self.db) as db:
            db.execute("UPDATE approval_tasks SET status='needs_review' WHERE queue_id=?",(submitted['queue_id'],))
        with self.assertRaises(RuntimeError):
            fail_for_manual_check(self.db,submitted['queue_id'],require_reason,expected='needs_review')
        self.assertEqual(get_task(self.db,submitted['queue_id'])['report_status'],'not_ready')

    def test_report_retry_after_restart_never_reexecutes_approval(self):
        self.push()
        executed = []
        def execute(task, confirming, outcome):
            executed.append(task["id"])
            confirming()
            outcome("1", "")
        def fail_report(*_):
            raise TimeoutError("report timeout")
        QueueWorker(self.db, execute, fail_report, self.logger).step()
        with connection(self.db) as db:
            row = db.execute("SELECT * FROM approval_tasks").fetchone()
            self.assertEqual(row["status"], "success")
            self.assertEqual(row["report_status"], "pending")
            self.assertEqual(row["report_attempts"], 1)
            db.execute("UPDATE approval_tasks SET report_next_at=0")
        self.assertEqual(recover_interrupted(self.db), 0)
        QueueWorker(self.db, execute, lambda *_: None, self.logger).step()
        self.assertEqual(executed, [230])
        self.assertEqual(get_task(self.db, row["queue_id"])["report_status"], "reported")

    def test_legacy_results_migrate_once_and_prevent_reapproval(self):
        path = self.folder / "old-results.json"
        path.write_text(json.dumps({"version": 1, "results": {"230": {
            "id": 230, "status": "1", "remark": "", "reported": True}}}), encoding="utf-8")
        self.assertEqual(import_legacy_results(self.db, path), 1)
        self.assertEqual(import_legacy_results(self.db, path), 0)
        self.assertEqual(self.push().json["queued_count"], 0)
        self.assertIsNone(claim_next(self.db))

    def test_only_one_worker_can_hold_lock(self):
        with WorkerLock(self.db):
            with self.assertRaises(RuntimeError):
                with WorkerLock(self.db):
                    self.fail("second consumer acquired lock")
        with WorkerLock(self.db):
            pass

    def test_delayed_retry_persists_budget_and_does_not_block_other_tasks(self):
        self.push()
        reports=[];runs=[]
        def execute(task,confirm,outcome):
            runs.append((task['id'],dict(task.execution_state)))
            if task['id']==230:
                task.execution_state.update(otp_attempts=1,restarted_environments=['env'])
                task.save_execution_state(task.execution_state)
                raise RetryableTaskError('CDP timeout')
            outcome('1','')
        worker=QueueWorker(self.db,execute,lambda *args:reports.append(args),self.logger)
        worker.step()
        with connection(self.db) as db:
            row=db.execute('SELECT * FROM approval_tasks').fetchone()
            self.assertEqual(row['status'],'pending');self.assertEqual(row['retry_count'],1)
            self.assertGreater(row['retry_next_at'],0);self.assertEqual(row['report_status'],'not_ready')
        self.assertFalse(worker.step())
        self.assertEqual(recover_interrupted(self.db),0)
        self.push(request_id='other-task',data=self.task(231))
        worker.step()
        self.assertEqual([r[0] for r in runs],[230,231])
        for expected in (2,3):
            with connection(self.db) as db:db.execute('UPDATE approval_tasks SET retry_next_at=0 WHERE task_id=230')
            worker.step()
            self.assertEqual(runs[-1][1]['otp_attempts'],1)
        with connection(self.db) as db:row=db.execute('SELECT * FROM approval_tasks WHERE task_id=230').fetchone()
        self.assertEqual(row['status'],'failed');self.assertEqual(row['retry_count'],2)
        self.assertIn('重试次数已耗尽',row['remark'])
        self.assertEqual(reports[-1][0:2],(230,'2'))

    def test_retryable_error_after_final_submit_never_requeues(self):
        self.push()
        def execute(task,confirm,outcome):confirm();raise RetryableTaskError('connection lost after approve')
        QueueWorker(self.db,execute,lambda *_:self.fail('uncertain must not report'),self.logger).step()
        with connection(self.db) as db:row=db.execute('SELECT * FROM approval_tasks').fetchone()
        self.assertEqual(row['status'],'needs_review');self.assertEqual(row['retry_count'],0)

    def test_existing_database_migration_preserves_tasks_and_is_repeatable(self):
        old=self.folder/'old-schema.sqlite3'
        with sqlite3.connect(old) as db:
            db.execute('''CREATE TABLE approval_tasks (
                queue_id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER NOT NULL UNIQUE,
                request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,
                phase TEXT NOT NULL DEFAULT 'not_started',result_status TEXT,remark TEXT NOT NULL DEFAULT '',
                report_status TEXT NOT NULL DEFAULT 'not_ready',report_attempts INTEGER NOT NULL DEFAULT 0,
                report_next_at REAL NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
            db.execute("INSERT INTO approval_tasks(task_id,request_id,payload,status,created_at,updated_at) VALUES(230,'old','{}','failed','old','old')")
        db.close()
        prepare_database(old);prepare_database(old)
        with connection(old) as db:row=db.execute('SELECT * FROM approval_tasks').fetchone()
        self.assertEqual(row['task_id'],230);self.assertEqual(row['status'],'failed')
        self.assertEqual(row['retry_count'],0);self.assertEqual(row['retry_next_at'],0)
        self.assertEqual(json.loads(row['execution_state']),{})


if __name__ == "__main__":
    unittest.main()
