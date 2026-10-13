"""推送绑卡执行器：保留手动步骤规则，提供结构化结果和提交前检查点。"""
import time
import uuid
from playwright.sync_api import sync_playwright

from shared.adspower import adspower_get
from billing.binding import (build_billing_url, billing_page_matches, bind_bank_card_feature_one,
                             edit_business_location_and_currency, edit_business_and_tax_info,
                             click_add_payment_method, click_payment_methods_navigation)
from billing.location import set_location_and_next
from billing.business_info import set_business_info_and_save
from billing.profile import read_selected_profile_name
from billing.payment_method import select_card_payment_method, select_card_and_next, click_card_payment_next
from billing.card_details import fill_card_details, click_card_save, click_card_done, card_details_targets
from billing.card_default import _scan_target, _no_dialog, set_card_as_default


class PreflightError(RuntimeError):
    """未开始页面操作，仅此错误允许尝试下一环境。"""


def verify_added_card(page, parameters, timeout=120):
    card = card_details_targets(parameters, require_name=False)
    month, year = map(int, card['expiry'].split('/'))
    args = dict(account=parameters['asset_id'], last4=card['card_number'][-4:],
                month=month, year=year, marker=uuid.uuid4().hex)
    deadline = time.monotonic() + timeout
    while True:
        _no_dialog(page)
        state = _scan_target(page, parameters, args)
        if state.get('ready') is True:
            return True
        if time.monotonic() >= deadline:
            raise RuntimeError('新增卡片结果待核查')
        time.sleep(0.1)


def execute_page(page, parameters, checkpoint):
    """进入此函数后失败一律待核查，不换环境或自动重做页面步骤。"""
    parameters = dict(parameters)
    flow = None
    try:
        checkpoint('workflow_started')
        parameters['name_on_card'] = read_selected_profile_name(page)
        entry = bind_bank_card_feature_one(page, parameters)
        if entry == 'payment_methods_opened':
            flow = 'second'
            click_add_payment_method(page, parameters)
            select_card_payment_method(page)
            click_card_payment_next(page)
        elif entry == 'get_started_clicked':
            flow = 'first'
            edit_business_location_and_currency(page, parameters)
            if set_location_and_next(page, parameters).get('matched') is not True:
                raise RuntimeError('地区设置待核查')
            edit_business_and_tax_info(page, parameters)
            set_business_info_and_save(page, parameters)
            select_card_and_next(page)
        else:
            raise RuntimeError('入口未确认')
        fill_card_details(page, parameters)
        submission = click_card_save(page, parameters, result_timeout=120,
                                     before_click=lambda: checkpoint('card_save'))
        if submission.get('save_clicked') is not True:
            raise RuntimeError('提交结果待核查')
        done = click_card_done(page, submission, ready_timeout=120,
                               before_click=lambda: checkpoint('card_done'))
        if done.get('done_clicked') is not True or done.get('done_step') != 'done_interface_exited':
            raise RuntimeError('Done 结果待核查')
        if flow == 'second':
            checkpoint('set_default')
            result = set_card_as_default(page, parameters, loading_timeout=120)
            if result.get('default_confirmed') is not True or result.get('other_defaults_cleared') is not True:
                raise RuntimeError('默认卡结果待核查')
            return dict(status='binding_verified', flow=flow, card_verified=True, default_confirmed=True)
        checkpoint('verify_card')
        if click_payment_methods_navigation(page, parameters, check_get_started=False) != 'payment_methods_opened':
            raise RuntimeError('卡片核查页面未确认')
        if verify_added_card(page, parameters) is not True:
            raise RuntimeError('卡片核查结果未确认')
        return dict(status='binding_verified', flow=flow, card_verified=True, default_confirmed=False)
    except Exception:
        result = dict(status='needs_review', reason='workflow_unconfirmed', card_verified=False, default_confirmed=False)
        if flow is not None:
            result['flow'] = flow
        return result


def execute_in_environment(environment_id, parameters, guard, checkpoint):
    guard(environment_id)
    checkpoint('connecting')
    with sync_playwright() as driver:
        try:
            data = adspower_get('/api/v1/browser/start', {'user_id': environment_id, 'ip_tab': 0})
            endpoint = data.get('ws', {}).get('puppeteer')
            if not isinstance(endpoint, str) or not endpoint:
                raise ValueError()
            browser = driver.chromium.connect_over_cdp(endpoint, timeout=30000)
            if not browser.contexts:
                raise ValueError()
            guard(environment_id)
            page = browser.contexts[0].new_page()
            response = page.goto(build_billing_url(parameters), wait_until='domcontentloaded', timeout=45000)
            if response is not None and response.status >= 400 or not billing_page_matches(page, parameters):
                raise ValueError()
        except Exception as exc:
            # 审批占用信号保留给消费者延后；浏览器错误仅交付固定文字。
            from billing.card_check_server import EnvironmentBusy
            if isinstance(exc, EnvironmentBusy):
                raise
            raise PreflightError('环境连接或账单页面加载失败') from None
        # 不关闭浏览器、环境或页面；驱动退出时断开本次控制连接。
        return execute_page(page, parameters, checkpoint)
