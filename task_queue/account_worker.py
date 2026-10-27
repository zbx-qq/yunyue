"""Google 表格账号队列的显式入口；不复用邀请消费者或生产启动器。"""
import argparse
import hashlib
import importlib
import json
import os
import time
from pathlib import Path

from shared.environment_lock import environment_lock
from task_queue.account_secrets import AccountSecretError
from task_queue.account_store import AccountStateError, AccountStore, DEFAULT_DATABASE
from task_queue.sheet_accounts import SheetClient, SheetError


class AccountRunner:
    def __init__(self, store, sheet, adapter=None, *, group_id='0'):
        self.store, self.sheet, self.adapter, self.group_id = store, sheet, adapter, group_id

    def sync(self):
        accounts = self.sheet.pending(group_id=self.group_id)
        self.store.ingest(accounts)
        return {account.task_id: account for account in accounts}

    def deliver(self):
        for row in self.store.rows('completed'):
            if row['next_report'] > self.store.clock() or row['completed_on'] is None:
                continue
            try:
                number = row['serial_number']
                if number is None:
                    if self.adapter is None:
                        continue
                    metadata = self.adapter.query_environment(environment_id=row['environment_id'])
                    if not isinstance(metadata, dict) or metadata.get('environment_id') != row['environment_id']:
                        raise AccountStateError('环境编号查询未匹配原环境')
                    number = metadata.get('serial_number')
                    self.store.save_number(row['task_id'], number)
                email = self.store.cipher.open(row['address'], row['task_id'])['email']
                if row['page_creation_result']:
                    self.sheet.write_result(email, number, row['completed_on'],
                                            page_creation_result=row['page_creation_result'])
                else:
                    self.sheet.write_result(email, number, row['completed_on'])
                from account_creation.ad_account_id import load_result
                ad = load_result(row['environment_id'], email=email)
                if ad is not None and ad.status == 'verified':
                    self.sheet.write_ad_account_id(email, ad.account_id, number)
                self.store.reported(row['task_id'])
            except Exception:
                # 保留 completed；异常/网络重试绝不回到 execute，不存第三方错误原文。
                self.store.report_failed(row['task_id'])

    def run_once(self):
        if self.adapter is None:
            raise AccountStateError('账号创建适配器尚未配置，不能执行真实任务')
        # 协调器锁由入口持有；旧 running 只标核查，禁止自动接管不明创建。
        self.store.recover()
        self.deliver()
        self.sync()
        for row in self.store.rows('pending'):
            # 队列等待期间人工改表/填号/改凭据，必须在执行前重新核对。
            current = {account.task_id: account for account in self.sheet.pending(group_id=self.group_id)}
            account = current.get(row['task_id'])
            if account is None or account.fingerprint != row['fingerprint']:
                self.store.stop(row['task_id'], 'source_ineligible' if account is None else 'source_changed')
                continue
            if not self.store.begin(row['task_id']):
                continue
            try:
                config = self.store.cipher.open(row['payload'], row['task_id'])
                result = self.adapter.execute(
                    task_id=row['task_id'], config=config, environment_id=row['environment_id'],
                    on_environment_created=lambda value, task=row['task_id']: self.store.bind_environment(task, value))
                if not isinstance(result, dict) or result.get('outcome') not in {'completed', 'close_pending', 'failed', 'review'}:
                    raise AccountStateError('创建适配器结果无效')
                environment = result.get('environment_id')
                if environment is not None:
                    self.store.bind_environment(row['task_id'], environment)
                if result['outcome'] in {'completed', 'close_pending'}:
                    self.store.complete(row['task_id'], environment, result.get('completed_on'),
                                        page_creation_result=result.get('page_creation_result', ''))
                else:
                    failed = result['outcome'] == 'failed'
                    self.store.stop(row['task_id'], 'execution_failed' if failed else 'execution_review', failed=failed)
            except Exception:
                self.store.stop(row['task_id'])
            self.deliver()
        return self.store.counts()


def load_adapter(path, runtime):
    try:
        module, name = path.split(':', 1)
        adapter = getattr(importlib.import_module(module), name)(runtime)
        if not callable(getattr(adapter, 'execute', None)) or not callable(getattr(adapter, 'query_environment', None)):
            raise ValueError
        return adapter
    except Exception:
        raise AccountStateError('账号创建适配器未就绪：需要 factory(runtime)、execute 和 query_environment') from None


def _read_api_key_file(value):
    if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
        raise AccountStateError('AdsPower API密钥文件必须使用绝对路径')
    try:
        key = Path(value).read_text(encoding='utf-8-sig').strip()
    except (OSError, UnicodeError, ValueError):
        raise AccountStateError('AdsPower API密钥文件无法读取') from None
    if not key or not key.isascii() or any(char.isspace() for char in key):
        raise AccountStateError('AdsPower API密钥文件内容无效')
    return key


def main(argv=None):
    parser = argparse.ArgumentParser(description='独立 Google 表格账号队列；status 只读，完成回填数字编号和实际完成日期')
    parser.add_argument('--config', required=True, help='仓库外 JSON 配置文件，不自动读取 .env 或 test.py')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--sync-only', action='store_true', help='读取候选账号并加密入库，不执行创建或写表')
    mode.add_argument('--status', action='store_true', help='仅查看本地状态数量')
    mode.add_argument('--deliver-only', action='store_true', help='仅补查已完成任务的编号并回填，不执行业务')
    mode.add_argument('--run-once', action='store_true', help='显式执行一次扫描/创建/回填')
    mode.add_argument('--watch', action='store_true', help='显式持续扫描/创建/回填')
    mode.add_argument('--resume', metavar='TASK_ID', help='仅将已绑定原环境的失败项恢复待执行，不立即运行')
    args = parser.parse_args(argv)
    previous_api_key = os.environ.get('ADSPOWER_API_KEY')
    key_applied = False
    try:
        config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
        sheet = SheetClient(**config['google'])
        runtime = config.get('execution', {})
        adapter = None
        if args.run_once or args.watch or (args.deliver_only and config.get('adapter')):
            if 'api_key_file' in runtime:
                os.environ['ADSPOWER_API_KEY'] = _read_api_key_file(runtime['api_key_file'])
                key_applied = True
            adapter = load_adapter(config.get('adapter', ''), runtime)
        store = AccountStore(config.get('database', str(DEFAULT_DATABASE)), sheet.source)
        runner = AccountRunner(store, sheet, adapter, group_id=config.get('group_id', '0'))
        # 同一 DB 只允许运行一个协调器；不使用时间租约强行抢占业务进程。
        lock_id = hashlib.sha256(str(store.database.resolve()).encode()).hexdigest()
        with environment_lock(lock_id, store.lock_directory):
            if args.status:
                print(json.dumps(store.counts(), ensure_ascii=False))
            elif args.resume:
                store.resume(args.resume)
                print('原环境任务已恢复待执行，本次未启动业务')
            elif args.sync_only:
                runner.sync()
                print(json.dumps(store.counts(), ensure_ascii=False))
            elif args.deliver_only:
                runner.deliver()
                print(json.dumps(store.counts(), ensure_ascii=False))
            else:
                interval = max(30, int(config.get('poll_seconds', 60)))
                while True:
                    try:
                        print(json.dumps(runner.run_once(), ensure_ascii=False), flush=True)
                    except SheetError:
                        if not args.watch:
                            raise
                        print('Google 读取暂未确认，保留原队列，下一轮重试；未跳过来源校验', flush=True)
                    if not args.watch:
                        break
                    time.sleep(interval)
        return 0
    except KeyboardInterrupt:
        print('已停止；保留队列和业务索引，未确认执行需核查')
        return 130
    except (SheetError, AccountStateError, AccountSecretError) as exc:
        print(str(exc))
        return 2
    except Exception:
        print('账号队列停止，请核查外部配置或原记录；不输出凭据和第三方响应')
        return 2
    finally:
        if key_applied:
            if previous_api_key is None:
                os.environ.pop('ADSPOWER_API_KEY', None)
            else:
                os.environ['ADSPOWER_API_KEY'] = previous_api_key


if __name__ == '__main__':
    raise SystemExit(main())
