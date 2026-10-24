"""显式手动运行的批量入口；创建/图片串行准备，独立进程执行已有环境断点流程。"""
import argparse
import hashlib
import json
import multiprocessing
import os
import re
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from account_creation import profiles
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic
from account_creation.api_rate_limit import ApiRateLimitError, BROWSER_START_INTERVAL
from account_creation.avatar_files import AvatarStore, DEFAULT_AVATAR_DIRECTORY
from account_creation.batch_state import BatchStateError, BatchStore, ENVIRONMENT
from account_creation.cover_files import CoverStore, DEFAULT_BACKGROUND_DIRECTORY
from account_creation.profile_remark import AdsPowerRemarkClient, ProfileRemarkReviewRequired
from account_creation.registration import RegistrationState, registration_identity, normalize_current_profile_name
from shared.environment_lock import EnvironmentInUse, environment_lock
from account_creation.page_submit_fallback import page_submission_attempt


class BatchInputError(ValueError):
    pass


AUTO_RETRY_LIMIT = 3
AUTO_RETRY_DELAY = 15
MAX_ACTIVE_TASKS = 3
BATCH_PAUSE_SECONDS = 10


@dataclass(frozen=True, repr=False)
class BatchAccount:
    row: int
    account: str
    fingerprint: str
    config: dict = field(repr=False)


@dataclass(frozen=True)
class BatchOptions:
    base_url: str = profiles.DEFAULT_BASE_URL
    avatar_directory: str = str(DEFAULT_AVATAR_DIRECTORY)
    background_directory: str = str(DEFAULT_BACKGROUND_DIRECTORY)
    target_business: str | None = None
    current_profile_name: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class BatchResult:
    row: int
    environment: str | None
    outcome: str
    reason: str = ''
    diagnostic: str = ''
    completed_on: str | None = None
    page_creation_result: str = ''
    recovery: dict | None = field(default=None, repr=False)


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def account_from_config(config, options, *, row=1):
    """队列与手动批量共用同一邮箱摘要/配置绑定，不改写输入来绕过旧记录。"""
    profiles.profile_spec_from_mapping(config)
    _, _, email, _ = registration_identity(config)
    binding = {**{k: v for k, v in vars(options).items() if k != 'current_profile_name'},
               'base_url': options.base_url.rstrip('/'),
               'avatar_directory': os.path.normcase(str(Path(options.avatar_directory).resolve())),
               'background_directory': os.path.normcase(str(Path(options.background_directory).resolve()))}
    fingerprint = _digest(json.dumps([config, binding], sort_keys=True, ensure_ascii=False))
    return BatchAccount(row, _digest(email.casefold()), fingerprint, config)


def parse_accounts(text, *, group_id='0', options=None):
    """整份验证通过后才允许调度；异常只报告行号，不回显字段。"""
    options = options or BatchOptions()
    profiles.AdsPowerProfileClient(options.base_url)
    records, seen = [], set()
    for row, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            parts = line.split()
            if len(parts) != 5:
                raise ValueError
            email, password, first, last, proxy = parts
            host, port, user, proxy_password = proxy.split(':')
            if not port.isascii() or not port.isdecimal() or '|' in password:
                raise ValueError
            account = _digest(email.casefold())
            if account in seen:
                raise BatchInputError(f'第 {row} 行邮箱重复，整批未启动')
            config = {
                'name': 'batch-' + account[:20], 'group_id': group_id,
                'remark': email, 'email_password': password, 'full_name': f'{first} {last}',
                'proxy': {'host': host, 'port': int(port), 'username': user, 'password': proxy_password},
            }
            records.append(account_from_config(config, options, row=row))
            seen.add(account)
        except BatchInputError:
            raise
        except (ValueError, TypeError, profiles.ProfileValidationError):
            raise BatchInputError(f'第 {row} 行格式无效：需要邮箱、密码、英文名、姓、四段代理；整批未启动') from None
    if not records:
        raise BatchInputError('没有有效账号行，整批未启动')
    return records


def read_accounts(path, **kwargs):
    try:
        path = Path(path)
        if path.stat().st_size > 4 * 1024 * 1024:
            raise BatchInputError('账号文件超过 4 MB，未读取')
        return parse_accounts(path.read_text(encoding='utf-8-sig'), **kwargs)
    except (OSError, UnicodeError):
        raise BatchInputError('账号文件无法按 UTF-8 读取，未启动') from None


class BatchClient(AdsPowerRemarkClient):
    def close_completed(self, environment):
        """按确切 ID 核实开关状态。失败留待下次只重试关闭，不启动环境。"""
        if not ENVIRONMENT.fullmatch(environment):
            raise BatchStateError('环境 ID 无效，未关闭')
        def active():
            data = self._remark_request('GET', '/api/v1/browser/active', params={'user_id': environment})
            status = data.get('status') if isinstance(data, dict) else None
            if status not in ('Active', 'Inactive'):
                raise BatchStateError('未能核实环境是否关闭')
            return status
        with environment_lock(environment):
            if active() == 'Inactive':
                return
            self._remark_request('GET', '/api/v1/browser/stop', params={'user_id': environment})
            for attempt in range(6):
                if active() == 'Inactive':
                    return
                if attempt < 5:
                    time.sleep(1)
            from account_creation.api_diagnostics import attach_diagnostic
            raise attach_diagnostic(BatchStateError('环境关闭尚未确认'), 'browser_stop', 'timeout')


def _safe_reason(exc):
    if isinstance(exc, ProfileRemarkReviewRequired):
        return 'remark'
    if isinstance(exc, ApiRateLimitError):
        return 'browser_start_gate' if exc.diagnostic.stage == 'browser_start_gate' else 'api_gate'
    # 原异常、网页正文及 traceback 不跨进程传播或落入批量记录。
    reasons = {
        'AvatarError': 'avatar', 'AvatarReviewRequired': 'avatar',
        'CoverError': 'cover', 'CoverReviewRequired': 'cover',
        'RegistrationError': 'registration', 'RegistrationReviewRequired': 'registration',
        'PageCreationReviewRequired': 'page_creation',
        'WebmailLoginError': 'webmail', 'InvitationMailError': 'invitation',
        'BrowserConnectionError': 'browser_control', 'WebmailEnvironmentBusy': 'busy',
        'NotificationPermissionError': 'notifications', 'SettingsNavigationReviewRequired': 'settings',
        'TwoFactorNavigationReviewRequired': 'two_factor', 'TwoFactorAccountReviewRequired': 'two_factor',
        'PasswordConfirmationReviewRequired': 'password', 'AuthenticationMethodReviewRequired': 'method',
        'TotpReauthReviewRequired': 'reauth', 'CenterContentPending': 'two_factor',
        'TotpKeyReviewRequired': 'key', 'ProfileRemarkReviewRequired': 'remark',
        'TotpCodeReviewRequired': 'code', 'TotpNextReviewRequired': 'next',
        'TotpDoneReviewRequired': 'done', 'ReturnHomeReviewRequired': 'home',
        'EnvironmentOpenError': 'browser', 'EnvironmentInUse': 'busy',
        'BatchStateError': 'state',
        'BrokenProcessPool': 'worker_interrupted',
    }
    return next((reasons[cls.__name__] for cls in type(exc).__mro__ if cls.__name__ in reasons), 'internal')


def _reserve_images(environment, options):
    AvatarStore(options.avatar_directory).reserve(environment)
    CoverStore(options.background_directory).reserve(environment)


def _precheck_images(options):
    AvatarStore(options.avatar_directory).check_available()
    CoverStore(options.background_directory).check_available()


def prepare_account(account, options, store, client, *, on_environment_created=None):
    """协调器按输入顺序调用；每项事务提交成功后才执行外部操作。"""
    with environment_lock(account.account, store.locks):
        if options.current_profile_name is not None:
            normalize_current_profile_name(options.current_profile_name)
            row = store.get(account.account, account.fingerprint)
            if row is None or row['creation'] != 'ready':
                raise BatchStateError('当前页面姓名参数仅用于原记录中已创建环境的单项续跑')
            RegistrationState(row['environment']).prepare(account.config, resume=True, require_submitted=True)
        else:
            row = store.register(account.account, account.fingerprint)
        if row['creation'] in ('creating', 'uncertain'):
            return BatchResult(account.row, None, 'review', 'creation_uncertain', row.get('diagnostic', ''))
        if row['creation'] in ('pending', 'rejected'):
            _precheck_images(options)
            store.update(account.account, account.fingerprint, creation='creating')
            try:
                created = client.create_profile(profiles.profile_spec_from_mapping(account.config))
                if not isinstance(created.environment_id, str) or not ENVIRONMENT.fullmatch(created.environment_id):
                    raise BatchStateError('创建响应的环境 ID 无效')
                store.update(account.account, account.fingerprint, creation='ready', environment=created.environment_id)
            except profiles.ProfileCreationError as exc:
                diagnostic = error_diagnostic(exc)
                store.update(account.account, account.fingerprint, creation='rejected', reason='creation_rejected', diagnostic=diagnostic)
                return BatchResult(account.row, None, 'failed', 'creation_rejected', diagnostic)
            except Exception as exc:
                # 包含成功响应后写盘失败；旧 creating 记录本身也禁止重发创建。
                diagnostic = error_diagnostic(exc)
                store.update(account.account, account.fingerprint, creation='uncertain', reason='creation_uncertain', diagnostic=diagnostic)
                return BatchResult(account.row, None, 'review', 'creation_uncertain', diagnostic)
            row = store.get(account.account, account.fingerprint)
        # 必须在 ready/ID 事务提交和回读之后、图片分配及后续业务之前同步通知。
        # 放在创建异常处理外，回调异常不能将已创建环境改为 uncertain/rejected。
        if on_environment_created is not None:
            on_environment_created(row['environment'])
        if row['outcome'] == 'completed' and row['close_state'] == 'closed':
            return BatchResult(account.row, row['environment'], 'completed', completed_on=row['completed_on'],
                               page_creation_result=row['page_creation_result'])
        if row['outcome'] != 'completed' and not row['images_ready']:
            _reserve_images(row['environment'], options)
            store.update(account.account, account.fingerprint, images_ready=1)
        token = uuid4().hex
        # 新 token 使崩溃前尚未启动的旧队列任务失效；已运行任务由账号锁保护。
        store.update(account.account, account.fingerprint, token=token, reason='', diagnostic='')
        return token


def _login(environment, config, options, *, on_window_opened=None):
    from account_creation.webmail import login_webmail_in_environment
    resume_options = ({'current_profile_name': options.current_profile_name}
                      if options.current_profile_name is not None else {})
    if on_window_opened is not None:
        resume_options['on_window_opened'] = on_window_opened
    return login_webmail_in_environment(
        environment, config, base_url=options.base_url, submit_profile=True,
        target_business=options.target_business, avatar_directory=options.avatar_directory,
        background_directory=options.background_directory, stagger_start=True, **resume_options)


@contextmanager
def _execution_slot(store, workers):
    # 父进程被杀后子进程可能仍在运行；同样并发设置重启也不能超额执行。
    with ExitStack() as stack:
        for number in range(workers):
            try:
                stack.enter_context(environment_lock(f'batch-worker-slot-{number}', store.locks))
                break
            except EnvironmentInUse:
                continue
        else:
            raise EnvironmentInUse('批量执行槽正被其他进程使用')
        yield


def execute_account(account, options, database, token, workers=1, *, login=None, client=None,
                    on_window_opened=None):
    """进程入口：每个 Playwright 连接只属于一个任务；完成先落盘再关闭。"""
    store = BatchStore(database)
    environment = None
    try:
        with environment_lock(account.account, store.locks), (_execution_slot(store, workers) if workers is not None else nullcontext()):
            row = store.get(account.account, account.fingerprint)
            if row is None or row['token'] != token or row['creation'] != 'ready':
                return BatchResult(account.row, None, 'review', 'superseded')
            environment = row['environment']
            if row['outcome'] != 'completed':
                store.update(account.account, account.fingerprint, outcome='running')
                try:
                    if login is None:
                        result = _login(environment, account.config, options, on_window_opened=on_window_opened)
                    else:
                        result = login(environment, account.config, options)
                    if result.environment_id != environment or result.facebook_home_status != 'opened':
                        raise BatchStateError('完整流程未确认回到首页，保留页面核查')
                    from account_creation.page_restriction import RESTRICTIONS
                    unavailable = (getattr(result, 'page_creation_required', False)
                        and getattr(result, 'page_creation_status', None) == 'unavailable'
                        and getattr(result, 'page_creation_restriction', None) in RESTRICTIONS
                        and getattr(result, 'page_id', None) is None)
                    if getattr(result, 'page_creation_required', False) and not unavailable and (
                            getattr(result, 'page_creation_status', None) != 'verified'
                            or not isinstance(getattr(result, 'page_id', None), str)
                            or not re.fullmatch(r'[1-9][0-9]*', result.page_id)
                            or getattr(result, 'completed_on', None) is None):
                        raise BatchStateError('公共主页及首次成功日期未确认，保留页面核查')
                except Exception as exc:
                    reason = _safe_reason(exc)
                    diagnostic = _record_failure(database, account, environment, 'failed', exc)
                    store.update(account.account, account.fingerprint, outcome='failed', reason=reason, diagnostic=diagnostic)
                    return BatchResult(account.row, environment, 'failed', reason, diagnostic)
                row = store.update(account.account, account.fingerprint, outcome='completed',
                                   completed_on=getattr(result, 'completed_on', None), reason='', diagnostic='',
                                   page_creation_result='无法创建主页' if unavailable else '')
            if row['close_state'] != 'closed':
                try:
                    (client or BatchClient(options.base_url)).close_completed(environment)
                    store.update(account.account, account.fingerprint, close_state='closed', reason='', diagnostic='')
                except Exception as exc:
                    diagnostic = _record_failure(database, account, environment, 'close_pending', exc)
                    store.update(account.account, account.fingerprint, reason='close_pending', diagnostic=diagnostic)
                    return BatchResult(account.row, environment, 'close_pending', 'close_pending', diagnostic,
                                       completed_on=row['completed_on'], page_creation_result=row['page_creation_result'])
            return BatchResult(account.row, environment, 'completed', completed_on=row['completed_on'],
                               page_creation_result=row['page_creation_result'])
    except Exception as exc:
        return BatchResult(account.row, environment, 'review', _safe_reason(exc),
                           _record_failure(database, account, environment, 'review', exc))


def _record_failure(database, account, environment, outcome, error):
    from account_creation.failure_history import record_failure
    from account_creation.ui_diagnostics import diagnose
    diagnostic = error_diagnostic(diagnose(error, 'workflow'))
    try:
        record_failure(database, environment, account.row, outcome, diagnostic)
    except (OSError, ValueError):
        # 最后一次原因仍由原批量索引保存；不能因日志故障重新执行业务。
        print(f'行 {account.row}：失败历史追加未确认，请保留批量索引中的诊断', flush=True)
    return diagnostic


def execute_with_retries(account, options, database, token, workers=1, *, on_window_opened=None):
    """一次人工批量启动中，失败后最多续跑三次；不重新准备环境或分配图片。"""
    submit_budget = {'failed_checks': 0}
    for attempt in range(AUTO_RETRY_LIMIT + 1):
        with page_submission_attempt(attempt, AUTO_RETRY_LIMIT, submit_budget):
            result = execute_account(account, options, database, token, workers,
                                     on_window_opened=on_window_opened)
        if result.outcome not in {'failed', 'close_pending'} or result.reason == 'state':
            return result
        if attempt == AUTO_RETRY_LIMIT:
            print(f'行 {account.row}：已达自动重试{AUTO_RETRY_LIMIT}次上限，保留页面和原进度', flush=True)
            return result
        # execute_account已经退出账号/执行槽/业务环境锁；等待不占用其他任务。
        if isinstance(on_window_opened, _WindowOpened):
            on_window_opened.attempt_failed()
        print_result(result)
        print(f'行 {account.row}：{AUTO_RETRY_DELAY}秒后自动重试 {attempt + 1}/{AUTO_RETRY_LIMIT}；'
              '复用原环境和断点', flush=True)
        time.sleep(AUTO_RETRY_DELAY)


def bind_environment(account, options, store, environment, client=None):
    """创建结果含糊时，由用户给出核实后的 ID；备注/唯一归属仍需回读验证。"""
    if not ENVIRONMENT.fullmatch(environment):
        raise BatchStateError('环境 ID 格式无效')
    with environment_lock(account.account, store.locks), environment_lock(environment):
        row = store.get(account.account, account.fingerprint)
        if row is None or row['creation'] not in ('creating', 'uncertain') or row['environment'] is not None:
            raise BatchStateError('只允许为已有创建待核查任务绑定 ID，不创建或替换环境')
        remark = (client or BatchClient(options.base_url)).get_remark(environment)
        expected = profiles.profile_spec_from_mapping(account.config).remark
        if remark != expected and not remark.startswith(expected + '|'):
            raise BatchStateError('指定环境备注与本行邮箱/密码不匹配，未绑定')
        store.update(account.account, account.fingerprint, creation='ready', environment=environment, reason='')


class _TaskProcessExecutor:
    """每次提交才创建一个独立spawn进程，不预启动整批空闲进程或受池容量卡住。"""
    def __enter__(self):
        self.stack = ExitStack()
        self.executors = {}
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def submit(self, worker, *args):
        executor = self.stack.enter_context(ProcessPoolExecutor(
            max_workers=1, mp_context=multiprocessing.get_context('spawn')))
        future = executor.submit(worker, *args)
        self.executors[future] = executor
        return future

    def reap(self, future):
        self.executors.pop(future).shutdown(wait=True)


@dataclass
class _WindowOpened:
    connection: object = field(repr=False)
    notified: bool = False

    def __call__(self):
        # 仅传单调时钟；不传账号资料、控制URL或网页内容。
        if not self.notified:
            self.connection.send(time.monotonic())
            self.notified = True

    def attempt_failed(self):
        # 首次尚未打开就失败，先让协调器启动下一项；重试仍经过公共窗口冷却槽。
        if not self.notified:
            self.connection.send(None)
            self.notified = True


def _cadenced_worker(worker, account, options, database, token, connection):
    return worker(account, options, database, token, None, on_window_opened=_WindowOpened(connection))


def run_batch(accounts, options, *, workers=None, store=None, client=None,
              executor_factory=None, worker=execute_with_retries, report=None, announce=None):
    if workers is not None and (type(workers) is not int or not 1 <= workers <= MAX_ACTIVE_TASKS):
        raise BatchInputError(f'显式并发上限须为 1 至 {MAX_ACTIVE_TASKS}；每批最多{MAX_ACTIVE_TASKS}项，全部结束后等待{BATCH_PAUSE_SECONDS}秒再运行下一批')
    if options.current_profile_name is not None and len(accounts) != 1:
        raise BatchInputError('当前页面姓名参数只允许单项续跑')
    if not accounts:
        return []
    store = store or BatchStore()
    client = client or BatchClient(options.base_url)
    results = []
    def emit(result):
        results.append(result)
        if report:
            report(result)
    with environment_lock('account-creation-batch-coordinator', store.locks):
        cadenced = workers is None
        # 每条任务保留本批名额直至全部重试结束；本批中途完成不补下一批。
        capacity = min(len(accounts), MAX_ACTIVE_TASKS) if cadenced else workers
        factory = executor_factory or (_TaskProcessExecutor if cadenced else lambda: ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context('spawn')))
        with ExitStack() as connections, factory() as executor:
            pending, iterator, exhausted, broken = {}, iter(accounts), False, False
            opening, next_launch = None, 0.0
            group_issued, total_issued = 0, 0
            while pending or not exhausted:
                # 先读取通知再处理完成结果：即使刚打开就失败，也保留15秒间隔。
                if opening is not None:
                    receiver = pending[opening][1]
                    if receiver.poll():
                        opened_at = receiver.recv()
                        now = time.monotonic()
                        if opened_at is not None and (type(opened_at) is not float or not 0 <= opened_at <= now):
                            raise BatchStateError('窗口启动通知无效，停止后续调度')
                        next_launch = now if opened_at is None else opened_at + BROWSER_START_INTERVAL
                        opening = None
                    elif opening.done():
                        # 未打开就结束（启动前失败/只关闭已完成项）不额外等待。
                        opening = None
                for future in [item for item in pending if item.done()]:
                    account, receiver, sender = pending.pop(future)
                    if receiver is not None:
                        receiver.close()
                        sender.close()
                    try:
                        emit(future.result())
                    except Exception as exc:
                        # 独立进程损坏只影响自身；旧共享池损坏才停止整池调度。
                        broken = broken or (not cadenced and isinstance(exc, BrokenProcessPool))
                        emit(BatchResult(account.row, None, 'review', 'worker_interrupted'))
                    if isinstance(executor, _TaskProcessExecutor):
                        executor.reap(future)
                if not pending and group_issued == MAX_ACTIVE_TASKS:
                    # 有限清单结束后无需再等；下一批不能提前领取、创建或分配图片。
                    if total_issued >= len(accounts):
                        exhausted = True
                        break
                    print(f'本批{group_issued}项已全部结束；{BATCH_PAUSE_SECONDS}秒后启动下一批', flush=True)
                    time.sleep(BATCH_PAUSE_SECONDS)
                    group_issued = 0
                while (len(pending) < capacity and not exhausted and opening is None
                       and group_issued < MAX_ACTIVE_TASKS
                       and (not cadenced or time.monotonic() >= next_launch)):
                    try:
                        account = next(iterator)
                    except StopIteration:
                        exhausted = True
                        break
                    group_issued += 1
                    total_issued += 1
                    if broken:
                        emit(BatchResult(account.row, None, 'review', 'worker_interrupted'))
                        continue
                    try:
                        prepared = prepare_account(account, options, store, client)
                        if isinstance(prepared, BatchResult):
                            emit(prepared)
                            continue
                        if announce:
                            announce(account.row, store.get(account.account)['environment'])
                        if cadenced:
                            receiver, sender = multiprocessing.Pipe(duplex=False)
                            connections.callback(receiver.close)
                            connections.callback(sender.close)
                            future = executor.submit(_cadenced_worker, worker, account, options,
                                                     store.database, prepared, sender)
                            pending[future] = (account, receiver, sender)
                            opening = future
                        else:
                            future = executor.submit(worker, account, options, store.database, prepared, workers)
                            pending[future] = (account, None, None)
                    except Exception as exc:
                        broken = isinstance(exc, BrokenProcessPool)
                        row = store.get(account.account)
                        if row and not isinstance(exc, EnvironmentInUse):
                            # 准备阶段的失败也需可查询；不改变创建和图片检查点。
                            try:
                                with environment_lock(account.account, store.locks):
                                    current = store.get(account.account)
                                    if current['fingerprint'] == account.fingerprint and current['outcome'] != 'completed':
                                        store.update(account.account, account.fingerprint, outcome='failed', reason=_safe_reason(exc),
                                                     diagnostic=error_diagnostic(exc))
                            except EnvironmentInUse:
                                pass
                        emit(BatchResult(account.row, row['environment'] if row else None, 'review', _safe_reason(exc), error_diagnostic(exc)))
                if pending:
                    wait(pending, timeout=.1, return_when=FIRST_COMPLETED)
                elif not exhausted and cadenced and group_issued < MAX_ACTIVE_TASKS:
                    time.sleep(min(.1, max(0, next_launch - time.monotonic())))
    return sorted(results, key=lambda item: item.row)


REASONS = {
    'creation_uncertain': '创建结果待核查，禁止重发；核实后用 --bind-row 绑定 ID',
    'creation_rejected': '创建未发送或被接口明确拒绝；排除原因后可重跑',
    'avatar': '头像步骤停止', 'cover': '背景图步骤停止', 'registration': '注册或恢复结果待核查',
    'page_creation': '公共主页创建或最终核查待确认；保留原断点，Create Page按剩余预算重试点击',
    'webmail': '邮箱登录或环境占用待核查', 'invitation': '邀请邮件待核查',
    'browser_control': '浏览器控制连接待核查；尚未进入网页业务',
    'notifications': '通知授权待核查', 'settings': '设置导航待核查', 'two_factor': '双重验证入口待核查',
    'password': '密码复核待核查', 'reauth': 'Next后的密码再次确认待核查；未重发Continue或Next',
    'method': '验证方式待核查', 'key': '密钥读取待核查',
    'remark': '备注保存待核查', 'code': '验证码填写待核查', 'next': '验证码提交待核查',
    'api_gate': 'API统一限速等待或记录待核查',
    'browser_start_gate': '窗口启动排队或冷却记录待核查',
    'done': '完成弹窗待核查', 'home': '返回首页待核查', 'browser': '浏览器启动待核查',
    'state': '持久化进度或配置需核查', 'busy': '任务正在其他进程执行，未重复启动',
    'superseded': '旧调度已失效，未执行', 'internal': '内部错误，请核查保留页面和进度',
    'worker_interrupted': '子进程中断；下次核查续跑', 'close_pending': '业务已完成；下次仅重试关闭环境',
}


def print_result(result):
    label = {'completed': '成功并已关闭', 'failed': '失败，保留页面',
             'review': '待核查', 'close_pending': '已完成，关闭待核查'}.get(result.outcome, result.outcome)
    print(f'行 {result.row}：{label}；environment_id={result.environment or "尚未确认"}'
          + (f'；{result.page_creation_result}' if result.page_creation_result else '')
          + (f'；{REASONS.get(result.reason, "进度需核查")}' if result.reason else '')
          + (f'；{ApiDiagnostic.decode(result.diagnostic).describe()}' if result.diagnostic else ''), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=f'每批最多{MAX_ACTIVE_TASKS}项，全部结束后等待{BATCH_PAUSE_SECONDS}秒再运行下一批；按原环境断点续跑')
    parser.add_argument('--file', required=True, help='外部 UTF-8 文件，每行：邮箱 密码 First Last host:port:user:password')
    parser.add_argument('--workers', type=int, help=f'限制同时执行数1至{MAX_ACTIVE_TASKS}；每批最多{MAX_ACTIVE_TASKS}项，整批结束后等待{BATCH_PAUSE_SECONDS}秒；保留原开窗冷却')
    parser.add_argument('--group-id', help='默认沿用本机 PROFILE_CONFIG 的分组，不读取其中的账号资料')
    parser.add_argument('--base-url', default=profiles.DEFAULT_BASE_URL)
    parser.add_argument('--avatar-directory', default=str(DEFAULT_AVATAR_DIRECTORY))
    parser.add_argument('--background-directory', default=str(DEFAULT_BACKGROUND_DIRECTORY))
    parser.add_argument('--invitation-business')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-only', action='store_true', help='只校验清单，不联网、不分配图片、不写进度')
    mode.add_argument('--status', action='store_true', help='只查看行号、环境 ID 和批量状态，不执行任务')
    mode.add_argument('--bind-row', type=int, help='创建含糊时绑定本文件行号；需同时提供 --environment-id；绑定后不运行')
    parser.add_argument('--environment-id')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--only-row', type=int, help='只执行或续跑指定原始行号，仍使用同一全局批量索引')
    selection.add_argument('--rows', type=int, nargs='+', help='只执行这些原始行号，按原清单顺序调度，例如18 19 20 21 22')
    parser.add_argument('--current-profile-name', help='账号改名后的当前页面姓名，仅配合--only-row续跑已有提交记录')
    args = parser.parse_args(argv)
    if args.workers is not None and not 1 <= args.workers <= MAX_ACTIVE_TASKS:
        parser.error(f'--workers 必须为 1 至 {MAX_ACTIVE_TASKS}')
    if bool(args.bind_row is not None) != bool(args.environment_id):
        parser.error('--bind-row 与 --environment-id 必须一起提供')
    if args.only_row is not None and (args.bind_row is not None or args.check_only):
        parser.error('--only-row 不能与 --bind-row / --check-only 同用')
    if args.rows is not None:
        if args.bind_row is not None or args.check_only:
            parser.error('--rows 不能与 --bind-row / --check-only 同用')
        if any(row < 1 for row in args.rows) or len(set(args.rows)) != len(args.rows):
            parser.error('--rows 需要不重复的正整数行号')
    if args.current_profile_name is not None and (args.only_row is None or args.status or args.check_only or args.bind_row is not None):
        parser.error('--current-profile-name 仅能配合 --only-row 执行已有注册的单项续跑')
    try:
        current_name = (normalize_current_profile_name(args.current_profile_name)
                        if args.current_profile_name is not None else None)
        options = BatchOptions(args.base_url, args.avatar_directory, args.background_directory,
                               args.invitation_business, current_name)
        group = args.group_id if args.group_id is not None else profiles.PROFILE_CONFIG.get('group_id', '0')
        accounts = read_accounts(args.file, group_id=group, options=options)
        scheduling = (f'每批最多{MAX_ACTIVE_TASKS}项，全部结束后等待{BATCH_PAUSE_SECONDS}秒再运行下一批；'
                      f'同时执行上限 {MAX_ACTIVE_TASKS if args.workers is None else args.workers}；保留原15秒开窗间隔')
        print(f'清单校验通过：{len(accounts)} 个账号；{scheduling}；失败后{AUTO_RETRY_DELAY}秒续跑，最多自动重试{AUTO_RETRY_LIMIT}次；成功关闭，失败保留', flush=True)
        if args.check_only:
            return 0
        if args.only_row is not None or args.bind_row is not None or args.rows is not None:
            selected = (set(args.rows) if args.rows is not None else
                        {args.only_row if args.only_row is not None else args.bind_row})
            accounts = [item for item in accounts if item.row in selected]
            if len(accounts) != len(selected):
                raise BatchInputError('所选行号不是有效账号行')
            print('本次仅选择行：' + ' '.join(str(item.row) for item in accounts) + f'；共 {len(accounts)} 个', flush=True)
        store = BatchStore()
        if args.status:
            for account in accounts:
                record = store.get(account.account, account.fingerprint)
                if record is None:
                    print(f'行 {account.row}：尚未开始')
                else:
                    print(f'行 {account.row}：{record["creation"]}/{record["outcome"]}/{record["close_state"]}；'
                          f'environment_id={record["environment"] or "尚未确认"}；{REASONS.get(record["reason"], "")}'
                          + (f'；{ApiDiagnostic.decode(record["diagnostic"]).describe()}' if record['diagnostic'] else ''))
            return 0
        if args.bind_row is not None:
            with environment_lock('account-creation-batch-coordinator', store.locks):
                bind_environment(accounts[0], options, store, args.environment_id)
            print('已回读核对并绑定环境 ID；本次未启动流程，重跑原批量命令即可继续')
            return 0
        results = run_batch(accounts, options, workers=args.workers, store=store, report=print_result,
                            announce=lambda row, environment: print(
                                f'行 {row}：开始/核查续跑；environment_id={environment}', flush=True))
        completed = sum(item.outcome == 'completed' for item in results)
        failed = sum(item.outcome == 'failed' for item in results)
        review = sum(item.outcome == 'review' for item in results)
        closing = sum(item.outcome == 'close_pending' for item in results)
        print(f'本次结束：成功并关闭 {completed}，失败 {failed}，待核查 {review}，完成但待关闭 {closing}；'
              '重跑同一命令核查续跑')
        return 0 if completed == len(results) else 1
    except KeyboardInterrupt:
        print('批量已中断，保留环境及进度；重跑原命令核查续跑，不要删除记录')
        return 130
    except (BatchInputError, BatchStateError, EnvironmentInUse, profiles.ProfileValidationError) as exc:
        print(str(exc))
        return 2
    except Exception:
        print('批量协调器停止，原记录及环境保留；请核查，不会自动重新创建')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
