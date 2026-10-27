"""原环境锁内执行公共主页流程；Create Page允许明确预算内重新点击。"""
from urllib.parse import urlsplit
from contextlib import ExitStack

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation import page_creation as dom, page_result
from account_creation.page_creation import PageCreationReviewRequired
from account_creation.two_factor_dom import active_elements
from account_creation.profile_navigation import profile_button, profile_menu, own_profile_links, valid_own_profile_link
from account_creation.workflow_state import PAGE_STEPS
from account_creation.page_restriction import watch_refusal, NAME_RESTRICTIONS
from account_creation.page_submit_log import PageSubmitLog
from account_creation.api_diagnostics import attach_diagnostic
from account_creation.registration import RegistrationReviewRequired
from account_creation.page_submit_fallback import (
    finish_exhausted_submission, submission_retry_allowed,
)


def _menu(page, name, timeout):
    dom._guard_home(page)
    avatar = profile_button(page)
    expect(avatar).to_have_count(1, timeout=timeout)
    expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout)
    menu = profile_menu(page)
    expect(menu).to_have_count(1, timeout=timeout)
    identity = own_profile_links(page, scope=menu)
    expect(identity).to_have_count(1, timeout=timeout)
    expect(identity).to_have_text(page_result._name_pattern(name), timeout=timeout)
    if not valid_own_profile_link(page, identity):
        raise PageCreationReviewRequired('本人菜单链接地址不符，未继续')
    expect(active_elements(menu.get_by_role('button', name='See all profiles', exact=True))).to_have_count(
        1, timeout=timeout)


def _profiles(page, name, timeout):
    dom._guard_home(page)
    title = active_elements(page.get_by_role('heading', name='Select profile', exact=True))
    expect(title).to_have_count(1, timeout=timeout)
    panel = active_elements(title.locator('xpath=ancestor::div[.//*[@role="list"]][1]'))
    expect(panel).to_have_count(1, timeout=timeout)
    dom._confirm_selected_person(panel, name, timeout)


def _destination(page, name, step, timeout):
    """该证据明确属于此动作的下一页；当前旧页不算动作未发送，不能重试。"""
    if step == 'avatar':
        return _menu(page, name, timeout)
    if step == 'profiles':
        return _profiles(page, name, timeout)
    if step in ('entry', 'public_select'):
        _, radio, other = dom._public_page_controls(page, timeout)
        if step == 'public_select':
            dom._confirm_public_selected(radio, other, timeout)
    elif step == 'public_next':
        dom._get_started_link(page, timeout)
    elif step == 'started':
        page.wait_for_url(lambda u: dom._facebook_page(u) and urlsplit(u).path.rstrip('/') == '/pages/creation',
                          timeout=timeout, wait_until='domcontentloaded')
        dom._creation_form(page, timeout)
    elif step == 'submit':
        dom._contact_setup_controls(page, name, timeout)
    elif step == 'contact':
        dom._customize_setup_main(page, timeout)
    elif step == 'customize':
        dom._whatsapp_setup_controls(page, timeout)
    elif step == 'whatsapp':
        dom._audience_setup_main(page, name, timeout)
    elif step == 'audience':
        dom._notification_setup_controls(page, name, timeout)
    elif step == 'notifications':
        page.wait_for_url(lambda u: dom._facebook_page(u) and urlsplit(u).path == '/profile.php',
                          timeout=timeout, wait_until='domcontentloaded')
        return page_result._page_surface(page, name, timeout)


def _submit_observation(log, snapshot):
    if log.click_started:
        log({'observed':'click_observed', 'not_observed':'click_not_observed',
             'unknown':'click_unknown'}[snapshot['delivery']])
    if snapshot['error']:
        log('platform_' + snapshot['error'])


def _submit_failure(log, reason):
    log('failed', reason=reason)
    return attach_diagnostic(PageCreationReviewRequired(
        'Create Page当前提交结果未确认，详见提交过程日志及剩余点击重试预算'), 'page_submit', reason)


def _run_submit(page, name, state, status, timeout):
    log = PageSubmitLog(state.path)
    log('resume_check' if status == 'attempting' else 'prepare_started')

    with ExitStack() as resources:
        try:
            watch = resources.enter_context(watch_refusal(page, recovering=status == 'attempting'))
        except (PlaywrightError, AssertionError):
            log('observer_failed')
            raise _submit_failure(log, 'page_submit_observer') from None
        try:
            step1_visible = active_elements(page.get_by_text('Step 1 of 5', exact=True)).count() > 0
            retry = (status == 'attempting' and not step1_visible
                     and not watch.snapshot()['restriction'] and submission_retry_allowed())
            if (status is None or retry) and watch.snapshot()['restriction'] not in NAME_RESTRICTIONS:
                if retry:
                    log('retry_click')
                else:
                    dom.prepare_page_creation_form(page, name, status='prepared', timeout_ms=timeout)
                    log('prepare_passed')

                def checkpoint(value):
                    state.mark_page('submit', 'attempting')
                    log('checkpoint_state_saved')
                    log('observer_arm_started')
                    try:
                        watch.arm()
                    except (PlaywrightError, AssertionError):
                        log('observer_failed')
                        raise attach_diagnostic(PageCreationReviewRequired('提交结果监视启用失败，未点击'),
                                                'page_submit', 'page_submit_observer') from None
                    log('observer_armed')

                dom.submit_page_creation(page, name, status='submitting' if retry else 'prepared',
                                         checkpoint=checkpoint, timeout_ms=timeout, trace=log, retry=retry)
            log('waiting')
            watch.wait(timeout)
        except (PlaywrightError, AssertionError, RegistrationReviewRequired) as error:
            snapshot = watch.snapshot()
            if (not snapshot['restriction'] or
                    state.page_status('submit') != 'attempting' and snapshot['restriction'] not in NAME_RESTRICTIONS):
                _submit_observation(log, snapshot)
                diagnostic = getattr(error, 'diagnostic', None)
                if diagnostic and diagnostic.stage == 'page_submit' and diagnostic.reason != 'page_submit_click_uncertain':
                    reason = diagnostic.reason
                elif snapshot['error']:
                    reason = 'page_submit_platform_error'
                elif log.click_returned:
                    reason = 'page_submit_no_transition'
                elif log.click_started:
                    reason = ('page_submit_click_unobserved' if snapshot['delivery'] == 'not_observed'
                              else 'page_submit_click_uncertain')
                elif status == 'attempting':
                    reason = log.previous_failure or 'page_submit_unconfirmed'
                else:
                    reason = 'page_submit_prepare'
                failure = _submit_failure(log, reason)
                if finish_exhausted_submission(page, state, reason, log):
                    return True
                raise failure from None
        snapshot = watch.snapshot()
        _submit_observation(log, snapshot)
        reason = snapshot['restriction']
        evidence_passed = False
        try:
            if reason:
                _, field, category, bio, area = dom._creation_form(page, timeout)
                if field.input_value() != name or not dom._brand_is_selected(area, category) or dom._bio_value(bio):
                    raise PageCreationReviewRequired('拒绝提示与原主页资料无法关联，不记录完成')
                evidence_passed = True
                log('result_evidence_passed')
                state.finish_page_unavailable(reason)
                log('restriction_recorded')
                return True
            _destination(page, name, 'submit', timeout)
            evidence_passed = True
            log('result_evidence_passed')
            state.mark_page('submit')
            log('step1_confirmed')
            return False
        except (PlaywrightError, AssertionError, RegistrationReviewRequired):
            log('result_save_failed' if evidence_passed else 'result_check_failed')
            raise _submit_failure(log, 'page_submit_result_save' if evidence_passed
                                  else 'page_submit_result_mismatch') from None


def run_page_creation(page, full_name, state, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """调用者持有原environment_lock；全部尝试和完成证据沿用原WorkflowState原子落盘。"""
    name = dom._page_name(full_name)
    if not state.record['page_required'] or state.status('home') != 'done':
        raise PageCreationReviewRequired('缺少公共主页任务或本人首页完成证据，未执行')
    if state.record['page_creation']['restriction']:
        return None
    if state.page_status('verify') == 'done':
        return state.record['page_creation']['page_id']
    actions = {
        'avatar': lambda: dom.open_profile_menu(page, timeout_ms=timeout_ms),
        'profiles': lambda: dom.click_see_all_profiles(page, name, timeout_ms=timeout_ms),
        'entry': lambda: dom.click_create_page_entry(page, name, timeout_ms=timeout_ms),
        'public_select': lambda: dom.select_public_page(page, timeout_ms=timeout_ms),
        'public_next': lambda: dom.click_public_page_next(page, timeout_ms=timeout_ms),
        'started': lambda: dom.click_get_started(page, timeout_ms=timeout_ms),
        'contact': lambda: dom.click_contact_setup_next(page, name, timeout_ms=timeout_ms),
        'customize': lambda: dom.click_customize_setup_next(page, timeout_ms=timeout_ms),
        'whatsapp': lambda: dom.click_whatsapp_setup_skip(page, timeout_ms=timeout_ms),
        'audience': lambda: dom.click_audience_setup_next(page, name, timeout_ms=timeout_ms),
        'notifications': lambda: dom.click_notification_setup_done(page, name, timeout_ms=timeout_ms),
    }
    try:
        for step in PAGE_STEPS[:-1]:
            status = state.page_status(step)
            if status == 'done':
                continue
            if step == 'submit':
                if _run_submit(page, name, state, status, timeout_ms):
                    return None
                continue
            if status is None:
                state.mark_page(step, 'attempting')
                actions[step]()
            # 包括点击送达后异常的下一次续跑：只核查目的页，不重新调用该动作。
            evidence = _destination(page, name, step, timeout_ms)
            if step == 'notifications':
                state.remember_page_id(evidence[1])
            state.mark_page(step)
        pending = state.page_status('verify') == 'attempting'
        if not pending:
            state.mark_page('verify', 'attempting')
        result = page_result.verify_created_page(page, name,
            expected_page_id=state.record['page_creation']['page_id'],
            allow_avatar_click=not pending, timeout_ms=timeout_ms)
        if result.get('page_creation_status') != 'verified':
            raise PageCreationReviewRequired('公共主页最终结果尚未核查，不记录完成')
        state.finish_page(result['page_id'])
        return result['page_id']
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('公共主页当前步骤结果待核查，断点已保留；不会重复提交') from None
