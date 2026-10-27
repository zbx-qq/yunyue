"""Restore one existing Facebook account; never register, reset passwords or change 2FA."""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from account_creation.registration import RegistrationReviewRequired
from account_creation.profile_home import _facebook_page, profile_is_confirmed
from account_creation.totp_code import _code_at
from account_creation.totp_setup import TotpSetupKey
from shared.paths import PROJECT_ROOT


REASONS = {
    'credentials_mismatch':'原环境登录资料与任务邮箱不符',
    'credentials_missing':'缺少原注册密码',
    'login_structure':'登录页面结构未能唯一核对',
    'login_rejected':'账号或密码被拒绝，请核查原账号',
    'login_verification':'登录需要人工验证或账号受限',
    'login_uncertain':'本轮登录结果尚未确认，未重复提交',
    'totp_missing':'登录要求验证码，但缺少已确认启用的原密钥',
    'totp_uncertain':'本轮登录验证码已提交，未重复发送',
    'totp_rejected':'登录验证码被拒绝，需要核查原密钥与系统时间',
    'identity_mismatch':'登录后未能确认原账号本人主页',
    'lease_lost':'原任务执行资格已失效，未提交登录',
}


class LoginRecoveryRequired(RegistrationReviewRequired):
    def __init__(self,reason):
        self.reason=reason if reason in REASONS else 'login_uncertain'
        super().__init__('恢复原账号登录：'+REASONS[self.reason])


@dataclass(frozen=True)
class LoginCredentials:
    email: str = field(repr=False)
    password: str = field(repr=False)
    key: object = field(default=None,repr=False)


def credentials_from_remark(remark,email,*,two_factor_enabled=False,allow_challenge_key=False):
    if not isinstance(remark,str) or not isinstance(email,str):
        raise LoginRecoveryRequired('credentials_mismatch')
    parts=remark.split('|')
    if parts[0].strip().casefold()!=email.strip().casefold():
        raise LoginRecoveryRequired('credentials_mismatch')
    if len(parts)<2 or not parts[1]:
        raise LoginRecoveryRequired('credentials_missing')
    key=None;tail=[part for part in parts[2:] if part]
    # A trusted, explicit authenticator challenge can prove 2FA is active even when old flags are missing.
    if (two_factor_enabled is True or allow_challenge_key is True) and len(tail)==1:
        try:key=TotpSetupKey(tail[0])
        except RegistrationReviewRequired:pass
        except Exception:pass
    return LoginCredentials(email,parts[1],key)


def is_login_page(page):
    return (_facebook_page(page.url)
            and page.locator('input[name="email"]').filter(visible=True).count()==1
            and page.locator('input[name="pass"][type="password"]').filter(visible=True).count()==1)


def _one(locator):
    locator=locator.filter(visible=True)
    if locator.count()!=1:
        raise LoginRecoveryRequired('login_structure')
    return locator


def _guard_form(page,form):
    if not _facebook_page(page.url):raise LoginRecoveryRequired('login_structure')
    form=_one(form)
    action=form.evaluate('(e)=>({action:e.action,method:e.method})')
    if action.get('method','').lower()!='post' or not _facebook_page(action.get('action','')):
        raise LoginRecoveryRequired('login_structure')
    return form


def _save(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as f:
            temporary=f.name;json.dump(data,f);f.flush();os.fsync(f.fileno())
        os.replace(temporary,path);temporary=None
    finally:
        if temporary:Path(temporary).unlink(missing_ok=True)


def restore_login(page,context,environment,email,password,full_name,*,directory=None,attempt_id=None,
                  key_provider=None,check_lease=None,timeout_ms=30000,require_profile=True):
    """Caller owns the environment. Submit each login/TOTP at most once per explicit task round."""
    if not isinstance(email,str) or email.count('@')!=1 or not isinstance(password,str) or not password:
        raise LoginRecoveryRequired('credentials_missing')
    if not _facebook_page(page.url):raise LoginRecoveryRequired('login_structure')
    attempt_id=attempt_id or os.environ.get('YUNYUE_CLUSTER_JOB') or str(os.getpid())
    identity=hashlib.sha256(email.strip().casefold().encode()).hexdigest()
    attempt=hashlib.sha256(str(attempt_id).encode()).hexdigest()
    path=Path(directory or PROJECT_ROOT/'work/account_creation/login_recovery')/(hashlib.sha256(environment.encode()).hexdigest()+'.json')
    old=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if old and old.get('identity')!=identity:raise LoginRecoveryRequired('credentials_mismatch')
    record={'identity':identity,'attempt':attempt,'stage':'prepared'}
    same=old.get('attempt')==attempt
    def checkpoint(stage):
        if check_lease and check_lease() is not True:raise LoginRecoveryRequired('lease_lost')
        record['stage']=stage;_save(path,record)
    try:
        if is_login_page(page):
            if same and old.get('stage')!='prepared':
                raise LoginRecoveryRequired(old.get('reason','login_uncertain'))
            entry=_one(page.locator('input[name="email"]'))
            secret=_one(page.locator('input[name="pass"][type="password"]'))
            form=_guard_form(page,page.locator('form').filter(has=entry).filter(has=secret))
            button=_one(form.get_by_role('button',name=re.compile(r'^(Log in|登录|登入)$',re.I)))
            given=entry.input_value().strip()
            if given and given.casefold()!=email.strip().casefold():raise LoginRecoveryRequired('credentials_mismatch')
            entry.fill(email);secret.fill(password)
            if entry.input_value().strip().casefold()!=email.strip().casefold() or secret.input_value()!=password:
                raise LoginRecoveryRequired('login_structure')
            _guard_form(page,form)
            if not button.is_enabled():raise LoginRecoveryRequired('login_structure')
            checkpoint('password_submitting');button.click(timeout=10000)
        elif not same:
            raise LoginRecoveryRequired('login_structure')
        deadline=time.monotonic()+timeout_ms/1000
        code_sent=same and old.get('stage')=='totp_submitting'
        profile_opened=False
        while time.monotonic()<deadline:
            target=urlsplit(page.url)
            ad_target=(require_profile is False and target.scheme=='https'
                       and target.hostname=='adsmanager.facebook.com' and target.port in (None,443)
                       and not target.username and not target.password)
            if not _facebook_page(page.url) and not ad_target:raise LoginRecoveryRequired('login_verification')
            body=page.locator('body').inner_text(timeout=5000)
            if code_sent and re.search(r'(?:incorrect|invalid|wrong) (?:security )?code|验证码.*(?:错误|无效)',body,re.I):
                raise LoginRecoveryRequired('totp_rejected')
            if re.search(r"incorrect password|password (?:you(?:'ve| have) entered|is incorrect)|wrong password|couldn.t find your account|account (?:has been|is) (?:disabled|suspended)|密码.*(?:错误|不正确)|找不到.*账号",body,re.I):
                raise LoginRecoveryRequired('login_rejected')
            code=page.locator('input[name="approvals_code"],input[autocomplete="one-time-code"]').filter(visible=True)
            if code.count():
                if code_sent:
                    page.wait_for_timeout(250);continue
                if code.count()!=1 or not re.search(r'authentication app|authenticator|双重验证|身份验证应用',body,re.I):
                    raise LoginRecoveryRequired('login_verification')
                key=key_provider() if key_provider else None
                if not isinstance(key,TotpSetupKey):raise LoginRecoveryRequired('totp_missing')
                form=_guard_form(page,code.locator('xpath=ancestor::form[1]'))
                submit=_one(form.get_by_role('button',name=re.compile(r'^(Continue|Submit|Next|继续|提交|下一步)$',re.I)))
                remaining=30-time.time()%30
                if remaining<5:page.wait_for_timeout(int((remaining+.2)*1000))
                current=_code_at(key,time.time());code.fill(current)
                if code.input_value()!=current or _code_at(key,time.time())!=current:
                    raise LoginRecoveryRequired('totp_uncertain')
                checkpoint('totp_submitting');code_sent=True;submit.click(timeout=10000)
                deadline=max(deadline,time.monotonic()+timeout_ms/1000)
                page.wait_for_timeout(200);continue
            path_name=urlsplit(page.url).path
            if re.search(r'checkpoint|challenge|confirmemail|recover',path_name,re.I) or page.locator('iframe[src*="recaptcha"],iframe[src*="hcaptcha"]').count():
                raise LoginRecoveryRequired('login_verification')
            cookies=context.cookies('https://www.facebook.com/')
            uid=next((c.get('value') for c in cookies if c.get('name')=='c_user'),None)
            if uid and re.fullmatch(r'[1-9][0-9]{4,31}',uid) and not is_login_page(page):
                if require_profile is False:
                    checkpoint('authenticated');return page
                if not profile_opened:
                    profile_opened=True;page.goto('https://www.facebook.com/me/',wait_until='domcontentloaded',timeout=timeout_ms)
                if profile_is_confirmed(page,full_name,require_actions=True):
                    checkpoint('authenticated');return page
            page.wait_for_timeout(250)
        raise LoginRecoveryRequired('identity_mismatch' if profile_opened else 'login_uncertain')
    except LoginRecoveryRequired as error:
        # Once a login/TOTP was sent, its unknown result is never blindly resubmitted in this round.
        if record['stage']!='prepared':
            record['reason']=error.reason;_save(path,record)
        raise
    except (PlaywrightError,AssertionError,ValueError):
        if record['stage']!='prepared':record['reason']='login_uncertain';_save(path,record)
        raise LoginRecoveryRequired('login_uncertain') from None
