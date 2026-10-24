"""Google 队列的业务边界：只执行原批量流程，不读取/修改表格或队列 status。"""
from copy import deepcopy
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from account_creation import batch, batch_state, profiles
from shared.environment_lock import environment_lock


class QueueAdapterError(RuntimeError):
    """固定脱敏错误；调用方保留任务核查，不得据此另建环境。"""


def _environment_id(value):
    if not isinstance(value, str) or not batch_state.ENVIRONMENT.fullmatch(value):
        raise QueueAdapterError('环境 ID 无效，请核查原记录')
    return value


def _absolute_path(runtime, key):
    value = runtime.get(key)
    if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
        raise QueueAdapterError('执行配置必须明确指定原批量库和图片目录的绝对路径')
    return Path(value).resolve()


class Adapter:
    def __init__(self, runtime):
        if not isinstance(runtime, dict):
            raise QueueAdapterError('执行配置必须为字典')
        database = _absolute_path(runtime, 'batch_database')
        # 原手动入口固定使用此库；配置另一个即使结构相同的空库也不能绕过原索引。
        # 迁移应连同项目/原 work 目录迁移，而非只改此 runtime 路径。
        if database != batch_state.DEFAULT_DATABASE.resolve():
            raise QueueAdapterError('batch_database 必须指向当前项目原批量索引，不能切换新库')
        avatar = _absolute_path(runtime, 'avatar_directory')
        background = _absolute_path(runtime, 'background_directory')
        base_url = runtime.get('base_url')
        if not isinstance(base_url, str) or not base_url.strip():
            raise QueueAdapterError('必须明确指定原 AdsPower 服务')
        target = runtime.get('target_business')
        if target is not None and (not isinstance(target, str) or not target.strip()):
            raise QueueAdapterError('target_business 无效')
        try:
            self.client = batch.BatchClient(base_url)
        except profiles.ProfileValidationError:
            raise QueueAdapterError('AdsPower 服务配置无效') from None
        self.options = batch.BatchOptions(base_url=base_url, avatar_directory=str(avatar),
                                          background_directory=str(background), target_business=target)
        self.store = batch_state.BatchStore(database)

    def _require_original_store(self):
        """只读前置检查；缺失/空库/哨兵丢失时不允许 BatchStore 自动初始化。"""
        try:
            path = self.store.database
            if (path.resolve() != batch_state.DEFAULT_DATABASE.resolve() or not path.is_file()
                    or path.with_suffix('.initialized').read_bytes() != b'1'):
                raise QueueAdapterError('原批量索引或初始化记录缺失，请恢复原记录')
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                version = db.execute('PRAGMA user_version').fetchone()[0]
                expected = batch_state.TASK_COLUMNS - {'completed_on', 'page_creation_result'}
                if version == 1:
                    expected = expected - {'diagnostic'}
                elif version == 3:
                    expected = batch_state.TASK_COLUMNS - {'page_creation_result'}
                elif version == 4:
                    expected = batch_state.TASK_COLUMNS
                elif version != 2:
                    raise QueueAdapterError('原批量索引版本无效，请核查')
                columns = {r[1] for r in db.execute('PRAGMA table_info(tasks)')}
                if columns != expected:
                    raise QueueAdapterError('原批量索引字段无效，请核查')
        except (OSError, sqlite3.Error):
            raise QueueAdapterError('原批量索引无法确认，请恢复原记录；不会新建') from None

    @staticmethod
    def _result(result):
        # 不暴露详细业务结果（含密钥）、配置或异常正文。
        payload = {'outcome': result.outcome, 'environment_id': result.environment,
                   'completed_on': result.completed_on}
        if result.page_creation_result:
            payload['page_creation_result'] = result.page_creation_result
        if result.reason:
            payload['reason'] = result.reason
        if result.diagnostic:
            payload['diagnostic'] = result.diagnostic
        return payload

    def execute(self, *, task_id, config, environment_id, on_environment_created):
        if (not isinstance(task_id, str) or not re.fullmatch(r'account-[a-f0-9]{64}', task_id)
                or not callable(on_environment_created)):
            raise QueueAdapterError('队列任务 ID 或环境回调无效')
        if environment_id is not None:
            _environment_id(environment_id)
        if not isinstance(config, dict) or set(config) != {
                'remark', 'email_password', 'full_name', 'proxy', 'name', 'group_id'}:
            raise QueueAdapterError('账号创建配置字段无效')
        try:
            account = batch.account_from_config(deepcopy(config), self.options)
        except (ValueError, TypeError):
            raise QueueAdapterError('账号创建资料无效，请核查') from None

        def notify(actual):
            # 同步传播失败；不执行图片分配/业务，不把已保存 ready 改成 uncertain。
            try:
                on_environment_created(actual)
            except Exception:
                raise QueueAdapterError('环境 ID 已保存，但队列回调失败；已停止后续操作') from None

        try:
            with environment_lock('account-creation-batch-coordinator', self.store.locks):
                self._require_original_store()
                with environment_lock(account.account, self.store.locks):
                    row = self.store.get(account.account, account.fingerprint)
                    if environment_id is not None and (
                            row is None or row['creation'] != 'ready' or row['environment'] != environment_id):
                        return self._result(batch.BatchResult(account.row, None, 'review', 'state'))
                    self.store.bind_queue_task(task_id, account.account, account.fingerprint)
                prepared = batch.prepare_account(account, self.options, self.store, self.client,
                                                 on_environment_created=notify)
                if isinstance(prepared, batch.BatchResult):
                    return self._result(prepared)
                # 直接同步执行，无新子进程；返回时原业务调用和关闭核查均已退出。
                # 复用批量层当前等待/追加3次重试、账号/实际环境锁及窗口启动冷却。
                result = batch.execute_with_retries(account, self.options, self.store.database, prepared,
                                                    workers=None)
                return self._result(result)
        except QueueAdapterError:
            raise
        except Exception as exc:
            # 包括配置绑定冲突、占用及准备失败；不回传可能属于另一配置的环境。
            return self._result(batch.BatchResult(account.row, None, 'review', batch._safe_reason(exc),
                                                 batch.error_diagnostic(exc)))

    def query_environment(self, *, environment_id):
        environment_id = _environment_id(environment_id)
        try:
            data = self.client._remark_request('GET', '/api/v1/user/list', params={
                'user_id': environment_id, 'page': 1, 'page_size': 100,
            })
        except Exception:
            raise QueueAdapterError('环境编号查询失败，仅可重试补查') from None
        rows = data.get('list') if isinstance(data, dict) else None
        matches = [row for row in rows if isinstance(row, dict) and row.get('user_id') == environment_id
                   ] if isinstance(rows, list) else []
        if len(matches) != 1:
            raise QueueAdapterError('环境编号查询未唯一匹配实际环境，仅可补查')
        serial = matches[0].get('serial_number')
        if type(serial) is int:
            serial = str(serial)
        if (not isinstance(serial, str) or not re.fullmatch(r'[0-9]+', serial)
                or not serial.strip('0')):
            raise QueueAdapterError('AdsPower 未返回有效数字编号，仅可补查')
        return {'environment_id': environment_id, 'serial_number': serial}


def create_adapter(runtime):
    return Adapter(runtime)
