"""Independent Page-only checkpoints. Never modifies original account workflows."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect
from account_creation import PAGE_READY_TIMEOUT_MS, page_creation as dom, page_result, page_workflow
from account_creation.completion_date import beijing_today, valid_completion_date
from account_creation.page_restriction import RESTRICTIONS, NAME_RESTRICTIONS
from account_creation.page_submit_fallback import (EXHAUSTED_REASON, page_submission_attempt,
                                                 valid_screenshot_path, valid_screenshot_file)
from account_creation.registration import RegistrationReviewRequired
from account_creation.workflow_state import PAGE_STEPS
from account_creation.profile_navigation import profile_button, profile_menu, own_profile_links, valid_own_profile_link
from account_creation.two_factor_dom import active_elements


class CompletionReviewRequired(RegistrationReviewRequired):
    pass


@dataclass(frozen=True, repr=False)
class CompletionJob:
    job_id: str
    parent_id: str
    environment: str
    account_name: str
    page_name: str
    mode: str
    source_closed: bool
    sync_confirmed: bool
    personal_complete: bool
    source_refusal: str | None = None
    previous_page_name: str | None = None
    source_step: str | None = None
    expected_page_id: str | None = None
    not_before: float = 0

    def validate(self, now=None, *, require_sync=True):
        if (not re.fullmatch(r'[a-zA-Z0-9_-]{1,160}', self.job_id)
                or not re.fullmatch(r'account-[a-f0-9]{64}', self.parent_id)
                or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', self.environment)
                or self.mode not in {'create', 'resume'}
                or self.source_closed is not True or type(self.sync_confirmed) is not bool
                or require_sync and self.sync_confirmed is not True
                or self.personal_complete is not True
                or isinstance(self.not_before, bool) or not isinstance(self.not_before, (float, int))
                or not 0 <= self.not_before <= 1e11
                or (time.time() if now is None else now) < self.not_before):
            raise CompletionReviewRequired('补建来源、关闭、同步或等待条件尚未确认')
        for value in (self.account_name, self.page_name):
            if not isinstance(value, str) or not value.strip() or len(value) > 100 or any(ord(c) < 32 for c in value):
                raise CompletionReviewRequired('账号或主页名称无效，未覆盖原资料')
        if self.expected_page_id is not None and not re.fullmatch(r'[1-9][0-9]*', self.expected_page_id):
            raise CompletionReviewRequired('已有主页ID无效')
        if self.mode == 'resume' and self.source_step not in PAGE_STEPS[7:]:
            raise CompletionReviewRequired('缺少已创建主页的可信继续步骤')
        if self.mode == 'create' and (self.source_step is not None or self.expected_page_id is not None):
            raise CompletionReviewRequired('已有创建证据应先核查，不能作为新建任务')
        if self.mode == 'create':
            if self.source_refusal not in {'not_attempted', 'account_too_new', 'too_many_pages', 'generic_location_name', 'already_managed_page_name'}:
                raise CompletionReviewRequired('缺少明确的未创建原因，先核查原结果')
            if not isinstance(self.previous_page_name, str) or not self.previous_page_name.strip():
                raise CompletionReviewRequired('缺少原主页名称绑定')
            if self.source_refusal in {'generic_location_name', 'already_managed_page_name'} and self.page_name == self.previous_page_name:
                raise CompletionReviewRequired('名称被拒绝，需要指定本次补建名称')
            if self.source_refusal in {'account_too_new', 'too_many_pages'} and self.not_before <= 0:
                raise CompletionReviewRequired('需要明确核对平台提示的等待条件')

    def binding(self):
        return hashlib.sha256(json.dumps(vars(self), sort_keys=True).encode()).hexdigest()


class CompletionState:
    """Only the supplement's progress is written; names remain in encrypted job payloads."""
    def __init__(self, job, directory):
        job.validate()
        self.path = Path(directory) / (hashlib.sha256(job.job_id.encode()).hexdigest() + '.json')
        self.binding = job.binding()
        if self.path.exists():
            try:
                self.record = json.loads(self.path.read_text(encoding='utf-8'))
                self._validate(self.record)
            except (ValueError, TypeError, KeyError, OSError):
                raise CompletionReviewRequired('补建断点损坏或任务绑定变化，保留原文件') from None
        else:
            prefix = PAGE_STEPS[:PAGE_STEPS.index(job.source_step)] if job.mode == 'resume' else ()
            self.record = {'version': 1, 'binding': self.binding, 'origin_step': job.source_step,
                           'page_required': True, 'completed_on': None,
                           'page_creation': {'steps': dict.fromkeys(prefix, 'done'),
                                             'page_id': job.expected_page_id, 'restriction': None, 'screenshot': None}}
            self._save(self.record)

    def _validate(self, r):
        p = r['page_creation']
        if (set(r) != {'version', 'binding', 'origin_step', 'page_required', 'completed_on', 'page_creation'}
                or r['version'] != 1 or r['binding'] != self.binding or r['page_required'] is not True
                or r['origin_step'] not in {None, 'observed_creation_form', *PAGE_STEPS[7:]}
                or set(p) != {'steps', 'page_id', 'restriction', 'screenshot'}
                or not isinstance(p['steps'], dict)
                or p['restriction'] is not None and p['restriction'] not in RESTRICTIONS
                or p['page_id'] is not None and not re.fullmatch(r'[1-9][0-9]*', p['page_id'])
                or any(k not in PAGE_STEPS or v not in {'attempting', 'done'} for k, v in p['steps'].items())):
            raise ValueError
        for i, step in enumerate(PAGE_STEPS):
            if step in p['steps'] and any(p['steps'].get(s) != 'done' for s in PAGE_STEPS[:i]):
                raise ValueError
        terminal = p['steps'].get('verify') == 'done' or p['restriction'] is not None
        if (bool(r['completed_on']) != terminal
                or terminal and not valid_completion_date(r['completed_on'])
                or p['steps'].get('verify') == 'done' and not p['page_id']
                or p['restriction'] == EXHAUSTED_REASON and not valid_screenshot_path(p['screenshot'], digest=self.path.stem)
                or p['restriction'] != EXHAUSTED_REASON and p['screenshot'] is not None):
            raise ValueError

    def _save(self, record):
        self._validate(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as stream:
                temporary = stream.name
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.record = record
        except OSError:
            raise CompletionReviewRequired('补建检查点未能确认保存，未继续') from None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def status(self, step):
        # Original personal completion is a mandatory source attestation, not rewritten steps.
        return 'done' if step == 'home' else None

    def page_status(self, step):
        return self.record['page_creation']['steps'].get(step)

    def mark_page(self, step, status='done'):
        p = self.record['page_creation']
        if (step not in PAGE_STEPS or status not in {'attempting', 'done'} or p['restriction']
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:PAGE_STEPS.index(step)])
                or self.page_status(step) == 'done' and status != 'done'
                or step == 'verify' and status == 'done'):
            raise CompletionReviewRequired('补建步骤顺序不符，未清除检查点')
        self._save({**self.record, 'page_creation': {**p, 'steps': {**p['steps'], step: status}}})

    def adopt_creation_form(self):
        p = self.record['page_creation']
        if p['steps'] or p['page_id'] or p['restriction']:
            raise CompletionReviewRequired('已有补建步骤，未重置创建入口')
        self._save({**self.record, 'origin_step': 'observed_creation_form',
                    'page_creation': {**p, 'steps': dict.fromkeys(PAGE_STEPS[:6], 'done')}})

    def finish_page_unavailable(self, reason, *, screenshot=None):
        p = self.record['page_creation']
        if (reason not in RESTRICTIONS or p['page_id'] or any(s in p['steps'] for s in PAGE_STEPS[7:])
                or (self.page_status('submit') != 'attempting' and
                    not (reason in NAME_RESTRICTIONS and self.page_status('submit') is None))
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:6])):
            raise CompletionReviewRequired('拒绝结果缺少原补建步骤证据')
        if p['restriction']:
            return
        if reason == EXHAUSTED_REASON:
            if not valid_screenshot_file(screenshot, digest=self.path.stem):
                raise CompletionReviewRequired('缺少已保存的Step1失败截图，不记录完成')
        elif screenshot is not None:
            raise CompletionReviewRequired('平台明确拒绝不接受其他截图结果，未记录完成')
        self._save({**self.record, 'completed_on': beijing_today(),
                    'page_creation': {**p, 'restriction': reason, 'screenshot': screenshot}})

    def remember_page_id(self, value):
        p = self.record['page_creation']
        if (not re.fullmatch(r'[1-9][0-9]*', value) or p['page_id'] not in (None, value)
                or self.page_status('notifications') not in {'attempting', 'done'}):
            raise CompletionReviewRequired('主页ID与原补建任务不符')
        self._save({**self.record, 'page_creation': {**p, 'page_id': value}})

    def finish_page(self, value):
        p = self.record['page_creation']
        if (p['restriction'] or not re.fullmatch(r'[1-9][0-9]*', value) or p['page_id'] not in (None, value)
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:-1])):
            raise CompletionReviewRequired('主页最终证据未确认')
        self._save({**self.record, 'completed_on': beijing_today(), 'page_creation': {
            **p, 'page_id': value, 'steps': {**p['steps'], 'verify': 'done'}}})


def run_completion(page, job, state, *, check_lease, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Caller owns original environment locally AND a live coordinator lease across machines."""
    job.validate()
    if state.binding != job.binding():
        raise CompletionReviewRequired('补建任务与断点绑定不一致')

    def lease():
        if not callable(check_lease) or check_lease(job) is not True:
            raise CompletionReviewRequired('跨机器占用尚未确认，未执行网页操作')

    lease()
    progress = state.record['page_creation']
    if progress['restriction'] or state.page_status('verify') == 'done':
        return {'outcome': 'unavailable' if progress['restriction'] else 'completed',
                'page_id': progress['page_id'], 'restriction': progress['restriction'],
                'completed_on': state.record['completed_on']}
    person, name = job.account_name, job.page_name
    if (job.mode == 'create' and not progress['steps']
            and urlsplit(page.url).path.rstrip('/') == '/pages/creation'):
        # A known refused form may be restored by cloud sync. Check the personal
        # identity before applying the user's explicit Page-only name change.
        main, field, category, bio, area = dom._creation_form(page, timeout_ms)
        if active_elements(main.get_by_text('Step 1 of 5', exact=True)).count():
            raise CompletionReviewRequired('当前已进入创建向导，先核查已创建结果')
        if field.input_value() not in {job.previous_page_name, name} or not dom._brand_is_selected(area, category) or dom._bio_value(bio):
            raise CompletionReviewRequired('同步后的原创建表单与补建任务不符')
        avatar = profile_button(page)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        if avatar.get_attribute('aria-expanded') == 'false':
            avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        menu = profile_menu(page)
        expect(menu).to_have_count(1, timeout=timeout_ms)
        identity = own_profile_links(page, scope=menu)
        expect(identity).to_have_count(1, timeout=timeout_ms)
        expect(identity).to_have_text(page_result._name_pattern(person), timeout=timeout_ms)
        if not valid_own_profile_link(page, identity):
            raise CompletionReviewRequired('补建页面账号身份未确认')
        avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'false', timeout=timeout_ms)
        lease()
        if field.input_value() != name:
            field.fill(name, timeout=timeout_ms)
            expect(field).to_have_value(name, timeout=timeout_ms)
        state.adopt_creation_form()
    actions = {
        'avatar': lambda: dom.open_profile_menu(page, timeout_ms=timeout_ms),
        'profiles': lambda: dom.click_see_all_profiles(page, person, timeout_ms=timeout_ms),
        'entry': lambda: dom.click_create_page_entry(page, person, timeout_ms=timeout_ms),
        'public_select': lambda: dom.select_public_page(page, timeout_ms=timeout_ms),
        'public_next': lambda: dom.click_public_page_next(page, timeout_ms=timeout_ms),
        'started': lambda: dom.click_get_started(page, timeout_ms=timeout_ms),
        'contact': lambda: dom.click_contact_setup_next(page, name, timeout_ms=timeout_ms),
        'customize': lambda: dom.click_customize_setup_next(page, timeout_ms=timeout_ms),
        'whatsapp': lambda: dom.click_whatsapp_setup_skip(page, timeout_ms=timeout_ms),
        'audience': lambda: dom.click_audience_setup_next(page, name, timeout_ms=timeout_ms),
        'notifications': lambda: dom.click_notification_setup_done(page, name, timeout_ms=timeout_ms),
    }
    for step in PAGE_STEPS[:-1]:
        status = state.page_status(step)
        if status == 'done':
            continue
        lease()
        if step == 'submit':
            if job.mode != 'create':
                raise CompletionReviewRequired('继续任务缺少已创建证据，未新建主页')
            if page_workflow._run_submit(page, name, state, status, timeout_ms):
                return run_completion(page, job, state, check_lease=check_lease, timeout_ms=timeout_ms)
            continue
        if status is None:
            state.mark_page(step, 'attempting')
            actions[step]()
        evidence = page_workflow._destination(page, person if step in {'avatar', 'profiles'} else name, step, timeout_ms)
        if step == 'notifications':
            state.remember_page_id(evidence[1])
        state.mark_page(step)
    lease()
    pending = state.page_status('verify') == 'attempting'
    if not pending:
        state.mark_page('verify', 'attempting')
    result = page_result.verify_created_page(page, name,
        expected_page_id=state.record['page_creation']['page_id'], allow_avatar_click=not pending, timeout_ms=timeout_ms)
    if result.get('page_creation_status') != 'verified':
        raise CompletionReviewRequired('补建结果未核实')
    state.finish_page(result['page_id'])
    return run_completion(page, job, state, check_lease=check_lease, timeout_ms=timeout_ms)


def execute_with_retries(page, job, state, *, check_lease, sleep=time.sleep, timeout_ms=PAGE_READY_TIMEOUT_MS):
    budget = {'failed_checks': 0}
    for attempt in range(4):
        try:
            with page_submission_attempt(attempt, 3, budget):
                return run_completion(page, job, state, check_lease=check_lease, timeout_ms=timeout_ms)
        except CompletionReviewRequired:
            raise
        except (RegistrationReviewRequired, PlaywrightError, AssertionError):
            if attempt == 3:
                raise CompletionReviewRequired('本轮补建未完成，保留原环境和断点，等待明确重试') from None
            sleep(15)
