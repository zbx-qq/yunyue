"""Read an existing personal ad account; never create accounts or submit settings."""
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

from shared.paths import PROJECT_ROOT
from shared.browser_control import bounded_browser_call

DIRECTORY = PROJECT_ROOT / 'work/account_creation/ad_account_ids'
SETTINGS_URL = 'https://adsmanager.facebook.com/adsmanager/manage/ad_account_settings/ad_account_setup/'

FAILURE_LABELS = {
    'personal_profile_not_confirmed':'未确认原账号已登录本人主页',
    'login_or_redirect':'广告设置页面要求登录或发生跳转',
    'settings_not_ready':'广告账户设置页面尚未就绪',
    'account_id_missing':'页面地址中没有可核实的广告账户ID',
    'selected_account_not_confirmed':'当前选中的广告账户未确认',
    'selector_id_mismatch':'选中的广告ID与页面地址不一致',
    'browser_read_failed':'广告账户页面读取失败',
    'read_not_confirmed':'广告ID未能核实',
}


@dataclass(frozen=True)
class AdAccountResult:
    status: str
    account_id: str = ''
    reason: str = ''


def account_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{4,29}', value):
        raise ValueError('Invalid ad account ID')
    return value


def state_path(environment, directory=None):
    return Path(directory or DIRECTORY) / (hashlib.sha256(environment.encode()).hexdigest() + '.json')


def load_result(environment, *, directory=None, email=None):
    path = state_path(environment, directory)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if data['environment'] != environment or email is not None and data['identity'] != identity(email):
        raise ValueError('Ad account result binding mismatch')
    result = AdAccountResult(**data['result'])
    if result.status not in {'reading', 'verified', 'unavailable'}:
        raise ValueError('Ad account result status invalid')
    if result.status == 'verified':
        account_id(result.account_id)
    elif result.account_id:
        raise ValueError('Unverified ad account ID')
    return result


def identity(email):
    return hashlib.sha256(email.strip().casefold().encode()).hexdigest()


def save_result(environment, email, result, *, directory=None):
    path = state_path(environment, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        json.dump({'environment': environment, 'identity': identity(email),
                   'result': asdict(result), 'updated': time.time()}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def inspect_result(url):
    """Read the sole valid act parameter from the official ad settings URL."""
    try:
        parsed = urlsplit(url)
        trusted=(parsed.scheme=='https' and parsed.hostname=='adsmanager.facebook.com'
                 and parsed.port in (None,443) and not parsed.username and not parsed.password)
    except ValueError:
        trusted=False
    if not trusted:
        return AdAccountResult('unavailable', reason='login_or_redirect')
    if not parsed.path.startswith('/adsmanager/manage/ad_account_settings'):
        return AdAccountResult('unavailable', reason='settings_not_ready')
    acts = parse_qs(parsed.query,keep_blank_values=True).get('act', [])
    if len(acts) != 1 or not re.fullmatch(r'[1-9][0-9]{4,29}', acts[0]):
        return AdAccountResult('unavailable', reason='account_id_missing')
    return AdAccountResult('verified', account_id(acts[0]))


def confirm_personal_session(context, full_name, *, timeout_ms=15000):
    """Prove the target's restored personal login before any Page write."""
    from account_creation.profile_home import profile_is_confirmed
    page = None
    try:
        page = context.new_page()
        response = page.goto('https://www.facebook.com/me/',wait_until='domcontentloaded',timeout=timeout_ms)
        if response is not None and response.status>=400:
            return False
        deadline=time.monotonic()+timeout_ms/1000
        while not profile_is_confirmed(page,full_name,require_actions=True):
            if time.monotonic()>=deadline:
                return False
            page.wait_for_timeout(250)
        return True
    except PlaywrightError:
        return False
    finally:
        if page is not None:
            try:
                bounded_browser_call(page,'close',timeout=5)
            except PlaywrightError:
                pass


def collect_after_failure(context, environment, email, full_name, registration_status, *, directory=None,
                          timeout_ms=15000, restore_login=None, allow_login_probe=False):
    """Verify the logged-in personal profile in a disposable tab; preserve failed workflow tabs."""
    if not allow_login_probe and registration_status not in {'submitting', 'submitted_needs_review', 'profile_home_opened'}:
        return None
    previous=load_result(environment,directory=directory,email=email)
    if previous and previous.status=='verified':return previous
    from account_creation.profile_home import profile_is_confirmed
    from account_creation.login_recovery import LoginRecoveryRequired,is_login_page
    page = None
    result = AdAccountResult('unavailable', reason='personal_profile_not_confirmed')
    try:
        page = context.new_page()
        response = page.goto('https://www.facebook.com/me/', wait_until='domcontentloaded', timeout=timeout_ms)
        if response is not None and response.status >= 400:
            raise PlaywrightError('Personal profile unavailable')
        deadline = time.monotonic() + timeout_ms / 1000
        while not profile_is_confirmed(page, full_name, require_actions=True):
            if restore_login and is_login_page(page):
                restore_login(page)
                if profile_is_confirmed(page,full_name,require_actions=True):
                    return collect(context,environment,email,directory=directory,retry=True)
            if time.monotonic() >= deadline:
                break
            page.wait_for_timeout(250)
        else:
            # Explicit task execution may refresh an earlier unavailable read; verified IDs are reused.
            return collect(context, environment, email, directory=directory, retry=True)
    except LoginRecoveryRequired as error:
        result=AdAccountResult('unavailable',reason=error.reason)
    except PlaywrightError:
        pass
    finally:
        if page is not None:
            try:
                bounded_browser_call(page, 'close', timeout=5)
            except PlaywrightError:
                pass
    # Do not overwrite a previously verified ID (or an interrupted durable read).
    if load_result(environment, directory=directory, email=email) is None:
        save_result(environment, email, result, directory=directory)
    return result


def _open_ad_settings(page,timeout_ms):
    try:
        page.goto(SETTINGS_URL,wait_until='commit',timeout=timeout_ms)
    except PlaywrightTimeoutError:
        # A loading timeout must not discard a valid ID already present in the final URL.
        if inspect_result(page.url).status!='verified':raise


def collect(context, environment, email, *, directory=None, retry=False, timeout_ms=45000,restore_login=None):
    """Caller holds environment lock. Persist outcome before browser is closed by caller."""
    previous = load_result(environment, directory=directory, email=email)
    if previous and (previous.status == 'verified' or not retry):
        return previous
    save_result(environment, email, AdAccountResult('reading'), directory=directory)
    from account_creation.login_recovery import LoginRecoveryRequired,is_login_page
    from account_creation.profile_home import _facebook_page
    page = None
    try:
        page = context.new_page()
        _open_ad_settings(page,timeout_ms)
        # ID comes only from the final URL; never read or open the account picker.
        deadline = time.monotonic() + timeout_ms / 1000
        login_attempted=False
        result = AdAccountResult('unavailable', reason='settings_not_ready')
        while time.monotonic() < deadline:
            url = page.url
            parsed = urlsplit(url)
            if restore_login and _facebook_page(url):
                result=AdAccountResult('unavailable',reason='login_or_redirect')
                if not login_attempted and is_login_page(page):
                    login_attempted=True;restore_login(page)
                    _open_ad_settings(page,timeout_ms)
                    deadline=time.monotonic()+timeout_ms/1000
                    continue
                if login_attempted:break
                page.wait_for_timeout(250);continue
            if parsed.scheme != 'https' or parsed.hostname != 'adsmanager.facebook.com':
                result = AdAccountResult('unavailable', reason='login_or_redirect')
                break
            result = inspect_result(url)
            if page.url != url:
                continue
            if result.status == 'verified':
                break
            page.wait_for_timeout(500)
    except LoginRecoveryRequired as error:
        result=AdAccountResult('unavailable',reason=error.reason)
    except PlaywrightError:
        result = AdAccountResult('unavailable', reason='browser_read_failed')
    # Disk failures must propagate: losing a verified ID must not silently close the environment.
    save_result(environment, email, result, directory=directory)
    if page is not None:
        try:
            bounded_browser_call(page, 'close', timeout=5)
        except PlaywrightError:
            pass
    return result
