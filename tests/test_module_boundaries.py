"""拆分后的依赖边界、数据目录与旧入口兼容性回归。"""
import ast
import importlib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ModuleBoundaryTests(unittest.TestCase):
    def test_dependencies_do_not_reintroduce_business_coupling(self):
        forbidden = {
            'shared': {'task_queue', 'invitation', 'billing', 'account_creation', 'automation', 'webhook_server'},
            'invitation': {'task_queue', 'billing', 'automation', 'approval_queue'},
            'billing': {'task_queue', 'invitation', 'automation', 'webhook_server'},
            'account_creation': {'task_queue', 'invitation', 'billing', 'automation', 'webhook_server'},
        }
        for package, excluded in forbidden.items():
            for path in (ROOT / package).glob('*.py'):
                for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                    names = ([node.module] if isinstance(node, ast.ImportFrom)
                             else [item.name for item in node.names] if isinstance(node, ast.Import)
                             else [])
                    for name in filter(None, names):
                        with self.subTest(path=str(path.relative_to(ROOT)), dependency=name):
                            self.assertNotIn(name.split('.')[0], excluded)

    def test_runtime_paths_stay_at_project_root(self):
        from task_queue import store
        from billing import card_check_queue, test_log
        from invitation import approval
        from shared import logging_support, paths
        self.assertEqual(paths.PROJECT_ROOT, ROOT)
        self.assertEqual(store.DEFAULT_DB, ROOT / 'work/webhook/messages.sqlite3')
        self.assertEqual(card_check_queue.APPROVAL_DB, store.DEFAULT_DB)
        self.assertEqual(card_check_queue.DEFAULT_DB, ROOT / 'work/billing_card_check/tasks.sqlite3')
        self.assertEqual(logging_support.LOG_FILE, ROOT / 'logs/automation.log')
        self.assertEqual(test_log.DEFAULT_LOG_PATH, ROOT / 'logs/bank-card-test.log')
        self.assertEqual(approval.DIAGNOSTICS_DIR, ROOT / 'work/approval_diagnostics')
        self.assertEqual(approval.TWO_FACTOR_SCREENSHOTS, ROOT / 'work/approval_screenshots')

    def test_legacy_imports_share_the_canonical_module(self):
        pairs = {
            'approval_queue': 'task_queue.store', 'webhook_server': 'task_queue.webhook',
            'automation': 'invitation.worker', 'facebook_approval': 'invitation.approval',
            'totp_support': 'invitation.totp', 'browser_control': 'shared.browser_control',
            'bank_card_binding_test': 'billing.binding', 'run_bank_card_test': 'billing.manual',
            'run_bank_card_check': 'billing.manual_check',
        }
        for suffix in ('business_info', 'card_check', 'card_check_queue', 'card_check_server',
                       'card_default', 'card_details', 'location', 'payment_method', 'profile',
                       'push_payload', 'test_log', 'test_secrets'):
            pairs['billing_' + suffix] = 'billing.' + suffix
        for old, new in pairs.items():
            with self.subTest(legacy=old):
                self.assertIs(importlib.import_module(old), importlib.import_module(new))

    def test_stop_signals_and_runtime_context_are_shared(self):
        from shared import errors, runtime, adspower
        from task_queue import store
        from invitation import worker
        for module in (store, worker, adspower):
            self.assertIs(module.ReviewRequired, errors.ReviewRequired)
            self.assertIs(module.RetryableTaskError, errors.RetryableTaskError)
        self.assertIs(worker.TASK_RUNTIME, runtime.TASK_RUNTIME)
        self.assertIs(adspower.TASK_RUNTIME, runtime.TASK_RUNTIME)
        self.assertIs(store.TaskValidationError, errors.TaskValidationError)

    def test_manual_defaults_cannot_run_a_real_card_or_account(self):
        from billing.manual import TEST_PUSH
        for field in ('card_no', 'cvv', 'expired_at', 'code', 'bm_code'):
            self.assertEqual(TEST_PUSH[field], '')
        self.assertEqual(TEST_PUSH['environment_ids'], ['example-environment'])
