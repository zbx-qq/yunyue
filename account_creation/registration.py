"""填写个人资料并单次提交；生日和提交检查点保存在 Git 忽略目录。"""
import calendar
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from account_creation import profiles
from shared.paths import PROJECT_ROOT


class RegistrationError(RuntimeError):
    """提交前校验失败，原因不包含密码或页面原文。"""


class RegistrationReviewRequired(RegistrationError):
    """已经开始提交或历史状态不确定，禁止自动再次 Submit。"""


@dataclass(frozen=True)
class RegistrationData:
    first_name: str = field(repr=False)
    last_name: str = field(repr=False)
    email: str = field(repr=False)
    password: str = field(repr=False)
    birthday: date = field(repr=False)


def execution_date():
    return datetime.now(timezone(timedelta(hours=8))).date()


def age_on(birthday, today):
    return today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))


def _years_ago(today, years):
    year = today.year - years
    return today.replace(year=year, day=min(today.day, calendar.monthrange(year, today.month)[1]))


def random_birthday(today=None):
    today = execution_date() if today is None else today
    earliest = _years_ago(today, 50) + timedelta(days=1)
    latest = _years_ago(today, 25)
    return earliest + timedelta(days=secrets.randbelow((latest - earliest).days + 1))


def registration_identity(config=None):
    config = profiles.PROFILE_CONFIG if config is None else config
    if not isinstance(config, Mapping):
        raise profiles.ProfileValidationError('注册资料必须为字典')
    full_name = config.get('full_name')
    if not isinstance(full_name, str) or len(full_name.split()) != 2:
        raise profiles.ProfileValidationError('full_name 请按英文名在前、姓在后填写两个词；复杂姓名需明确拆分规则')
    first_name, last_name = full_name.split()
    email, password = config.get('remark'), config.get('email_password')
    if (not isinstance(email, str) or email.strip().count('@') != 1 or '|' in email
            or any(c.isspace() for c in email.strip()) or not all(email.strip().split('@'))):
        raise profiles.ProfileValidationError('remark 只填写邮箱地址')
    if not isinstance(password, str) or not password.strip():
        raise profiles.ProfileValidationError('请填写 email_password，注册密码直接使用此邮箱密码')
    return first_name, last_name, email.strip(), password


def normalize_current_profile_name(value):
    """用户明确提供的改名，仅用于已有提交记录的页面核对，不改原身份摘要。"""
    if (not isinstance(value, str) or len(value) > 200 or len(value.split()) != 2
            or any(ord(c) < 32 for c in value)):
        raise profiles.ProfileValidationError('当前页面姓名需要英文名和姓两个词，不能包含控制字符')
    return ' '.join(value.split())


class RegistrationState:
    """调用方需在公共环境锁内使用；文件不保存姓名、邮箱或密码。"""
    def __init__(self, environment_id, directory=None):
        if not isinstance(environment_id, str) or not environment_id.strip():
            raise profiles.ProfileValidationError('注册需要明确环境 ID')
        root = Path(directory) if directory is not None else PROJECT_ROOT / 'work/account_creation/registration'
        self.path = root / (hashlib.sha256(environment_id.strip().encode()).hexdigest() + '.json')
        self.record = None

    def _save(self, record):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as handle:
                temporary = handle.name
                json.dump(record, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            self.record = record
        except OSError:
            raise RegistrationError('无法保存注册检查点，本次停止操作') from None
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def prepare(self, config=None, today=None, *, resume=False, require_submitted=False):
        first, last, email, password = registration_identity(config)
        today = execution_date() if today is None else today
        identity = hashlib.sha256((email.casefold() + '\0' + first + '\0' + last).encode()).hexdigest()
        if self.path.exists():
            try:
                record = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(record, dict) or record.get('version') != 1:
                    raise ValueError
                if record.get('status') not in {'prepared', 'submitting', 'submitted_needs_review', 'profile_home_opened'}:
                    raise ValueError
                if require_submitted and record['status'] == 'prepared':
                    raise RegistrationReviewRequired('当前页面姓名参数仅用于已有注册提交记录的续跑，未开始新注册')
                if record.get('status') != 'prepared' and not resume:
                    raise RegistrationReviewRequired('该环境已有提交检查点，请先人工核查，禁止自动重复注册')
                if record.get('identity') != identity:
                    raise RegistrationError('注册资料与已有检查点不一致，请先核对')
                birthday = date.fromisoformat(record['birthday'])
            except (OSError, ValueError, KeyError, TypeError):
                raise RegistrationError('注册检查点无法读取，请先人工核查') from None
            self.record = record
        else:
            if require_submitted:
                raise RegistrationReviewRequired('缺少原注册提交记录，未按当前页面姓名创建新记录或注册')
            birthday = random_birthday(today)
            self._save({'version':1, 'identity':identity, 'birthday':birthday.isoformat(), 'status':'prepared'})
        if self.record['status'] == 'prepared' and not 25 <= age_on(birthday, today) < 50:
            raise RegistrationError('已保存生日不再满足 25 至 49 周岁范围，请先核对')
        return RegistrationData(first, last, email, password, birthday)

    def confirm_existing_profile(self):
        """仅在恢复器核对本人主页后调用；永不恢复为可提交状态。"""
        if self.record is None or self.record.get('status') not in {
                'submitting', 'submitted_needs_review', 'profile_home_opened'}:
            raise RegistrationReviewRequired('没有可核查的注册提交记录，未修改检查点')
        self._save({**self.record, 'status': 'profile_home_opened'})

    def checkpoint(self, status):
        if self.record is None or status not in {'submitting', 'submitted_needs_review', 'profile_home_opened'}:
            raise RegistrationError('注册检查点状态无效')
        if status == 'submitting' and self.record.get('status') != 'prepared':
            raise RegistrationReviewRequired('已有提交记录，禁止重复点击 Submit')
        if status == 'submitted_needs_review' and self.record.get('status') != 'submitting':
            raise RegistrationError('注册提交检查点顺序无效')
        if status == 'profile_home_opened' and self.record.get('status') != 'submitted_needs_review':
            raise RegistrationReviewRequired('个人主页检查点顺序无效，请人工核查')
        self._save({**self.record, 'status':status})


def _field(page, pattern):
    control = page.get_by_label(re.compile(pattern, re.I))
    if control.count() != 1:
        raise RegistrationError('注册表单字段缺失或不唯一，未提交')
    return control


def _date_format(control):
    if control.get_attribute('type') == 'date':
        return '%Y-%m-%d'
    hint = control.get_attribute('placeholder') or control.get_attribute('data-date-format') or ''
    match = re.fullmatch(r'\s*(yyyy|mm|dd)([-/.])(yyyy|mm|dd)\2(yyyy|mm|dd)\s*', hint.lower())
    if not match or set(match.group(1, 3, 4)) != {'yyyy', 'mm', 'dd'}:
        raise RegistrationError('无法确认生日的年月日顺序，未猜测或提交')
    tokens = {'yyyy':'%Y', 'mm':'%m', 'dd':'%d'}
    return match.group(2).join(tokens[t] for t in match.group(1, 3, 4))


def _date_part(page, label, autocomplete):
    locator = page.get_by_label(re.compile(label, re.I))
    if locator.count() != 1:
        locator = page.locator(f'[autocomplete="{autocomplete}"]:visible')
    if locator.count() != 1:
        raise RegistrationError('生日年月日控件缺失或不明确，未提交')
    return locator


def _number_from_label(text, month=False):
    text = text.strip().casefold()
    if month:
        for number in range(1, 13):
            if text in {calendar.month_name[number].casefold(), calendar.month_abbr[number].casefold()}:
                return number
    match = re.fullmatch(r'(\d+)\s*[年月日]?', text)
    return int(match.group(1)) if match else None


def _fill_date_part(control, number, month=False, timeout_ms=30000):
    if control.evaluate('(e) => e.tagName') == 'SELECT':
        options = control.locator('option').evaluate_all('(options) => options.map(o=>({value:o.value,text:o.textContent}))')
        matches = [o['value'] for o in options if _number_from_label(o['text'], month) == number]
        if len(matches) != 1:
            raise RegistrationError('无法明确匹配生日下拉选项，未提交')
        control.select_option(value=matches[0], timeout=timeout_ms)
    else:
        control.fill(str(number), timeout=timeout_ms)


def _read_date_part(control, month=False):
    text = (control.locator('option:checked').inner_text() if control.evaluate('(e)=>e.tagName') == 'SELECT'
            else control.input_value())
    result = _number_from_label(text, month)
    if result is None:
        raise RegistrationError('生日控件回读失败，未提交')
    return result


_ENGLISH_MONTHS = 'January February March April May June July August September October November December'.split()
_MONTH_NUMBER = {label.casefold(): number for number, name in enumerate(_ENGLISH_MONTHS, 1)
                 for label in (name, name[:3])}


def _read_single_birthday(control, input_format):
    """文本日期控件可能在失焦后显示英文月份；只解析明确格式，不猜数字顺序。"""
    value = control.input_value().strip()
    try:
        return datetime.strptime(value, input_format).date()
    except ValueError:
        if control.get_attribute('type') == 'date':
            raise
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return date.fromisoformat(value)
    match = re.fullmatch(r'(?P<month>[A-Za-z]+)\s+(?P<day>[0-9]{1,2}),?\s+(?P<year>[0-9]{4})', value)
    if match is None:
        match = re.fullmatch(r'(?P<day>[0-9]{1,2})\s+(?P<month>[A-Za-z]+)\s+(?P<year>[0-9]{4})', value)
    if match is None or match['month'].casefold() not in _MONTH_NUMBER:
        raise ValueError
    # 固定英文映射，避免Python运行主机的locale影响月份解析。
    return date(int(match['year']), _MONTH_NUMBER[match['month'].casefold()], int(match['day']))


def fill_birthday(page, birthday, timeout_ms=30000):
    single = page.get_by_label(re.compile(r'^(Birthday|Date of birth|生日|出生日期)$', re.I))
    if single.count() == 1 and single.evaluate('(e)=>e.tagName') == 'INPUT':
        input_format = _date_format(single)
        single.fill(birthday.strftime(input_format), timeout=timeout_ms)
        single.press('Tab', timeout=timeout_ms)
        try:
            actual = _read_single_birthday(single, input_format)
        except ValueError:
            raise RegistrationError('无法识别生日控件的回读日期，未提交') from None
    else:
        year = _date_part(page, r'^(Year|出生年份|年)$', 'bday-year')
        month = _date_part(page, r'^(Month|出生月份|月)$', 'bday-month')
        day = _date_part(page, r'^(Day|出生日|日)$', 'bday-day')
        _fill_date_part(year, birthday.year, timeout_ms=timeout_ms)
        _fill_date_part(month, birthday.month, month=True, timeout_ms=timeout_ms)
        _fill_date_part(day, birthday.day, timeout_ms=timeout_ms)
        try:
            actual = date(_read_date_part(year), _read_date_part(month, True), _read_date_part(day))
        except ValueError:
            raise RegistrationError('页面没有接受生成的生日，未提交') from None
    if actual != birthday:
        raise RegistrationError('页面生日与生成值不一致，可能年月日被交换，未提交')


def fill_and_submit_profile(page, data, checkpoint, *, timeout_ms=30000):
    """校验并点击一次 Submit；点击后只报告已提交待核查，不宣称创建成功。"""
    if getattr(page, '_yunyue_registration_started', False):
        raise RegistrationReviewRequired('本页面已经开始提交，禁止重复点击 Submit')
    try:
        origin = urlsplit(page.url)
        if (origin.scheme != 'https' or origin.hostname not in {'www.facebook.com', 'facebook.com'}
                or origin.path.rstrip('/') != '/chinabusinesses/userprofile'):
            raise RegistrationError('当前不是指定的个人资料创建页面，未提交')
        if not 25 <= age_on(data.birthday, execution_date()) < 50:
            raise RegistrationError('生日年龄不符合范围，未提交')
        first = _field(page, r'^(First name|名)$')
        last = _field(page, r'^(Last name|姓)$')
        email = _field(page, r'^(Email|电子邮箱|邮箱)$')
        password = _field(page, r'^(Password|密码)$')
        if email.input_value().strip().casefold() != data.email.casefold():
            raise RegistrationError('邀请邮箱与配置不一致，未填写密码或提交')
        first.fill(data.first_name, timeout=timeout_ms)
        last.fill(data.last_name, timeout=timeout_ms)
        password.fill(data.password, timeout=timeout_ms)
        custom = page.get_by_role('radio', name=re.compile(r'^(Custom|自定义)$', re.I))
        if custom.count() != 1:
            raise RegistrationError('无法唯一定位 Custom 性别选项，未提交')
        custom.check(timeout=timeout_ms)
        fill_birthday(page, data.birthday, timeout_ms)
        if (first.input_value() != data.first_name or last.input_value() != data.last_name
                or password.input_value() != data.password or not custom.is_checked()
                or email.input_value().strip().casefold() != data.email.casefold()):
            raise RegistrationError('资料回读与预期不一致，未提交')
        if page.locator('[aria-invalid="true"]:visible').count():
            raise RegistrationError('页面有无效资料字段，未提交')
        invalid = page.locator('input:visible,select:visible,textarea:visible').evaluate_all(
            '(controls)=>controls.some(e=>e.willValidate && !e.checkValidity())')
        if invalid:
            raise RegistrationError('页面仍有未满足的必填字段，未提交')
        submit = page.get_by_role('button', name=re.compile(r'^(Submit|提交)$', re.I))
        if submit.count() != 1:
            raise RegistrationError('提交按钮缺失或不唯一，未提交')
        deadline = time.monotonic() + timeout_ms / 1000
        while not submit.is_enabled() and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        if not submit.is_enabled():
            raise RegistrationError('Submit 按钮仍未启用，未提交')
        checkpoint('submitting')
        page._yunyue_registration_started = True
        try:
            submit.click(timeout=timeout_ms)
            checkpoint('submitted_needs_review')
        except (PlaywrightError, RegistrationError):
            raise RegistrationReviewRequired('Submit 已开始执行，结果需要人工核查，禁止自动重试') from None
        return 'submitted_needs_review'
    except PlaywrightError:
        raise RegistrationError('注册页面操作失败，未自动重试，请查看保留页面') from None
