"""绑卡、换卡流程的独立浏览器测试脚本。

目前支持打开账单页面、点击 Get started，以及编辑 Business location and currency。
页面加载后没有 Get started 时，点击任务对应的 Payment methods 导航、Add payment method，选择银行卡并点击 Next，填写复核后可依次点击 Save、Done，各一次。
第二种流程 Done 后按尾号和有效期定位目标卡，点击菜单及确认弹窗的 Set as default，再关闭目标卡成功提示的 Done，核查 Default 标记及旧卡标记消失。
--flow second 明确选择第二种情况；配合 --save-card 依次点击 Save、Done，保留最终页面。
绑卡先从头像面板获取当前选中 Facebook 资料名称，再设置三项、Next、企业税务 Edit、地址 Save、选择银行卡、总览 Next。
点击总览 Next 后填写并复核银行卡信息；第一种情况 --save-card 可提交最终 Save 一次，再点击 Done 一次。
location-next 可单独测试至地区设置后的 Next；edit-tax 可单独打开企业和税务信息编辑。
set-location 可单独测试三项设置，停在 Next 之前。
运行方式：python bank_card_binding_test.py --feature 1 --asset-id <资产ID> --business-id <业务ID>
          --country <国家> --currency <货币> --timezone <具体时区>
          --street-address-1 <街道地址> --city <城市> --state <州或省> --zip-code <邮编>
fill-business 单独测试地址填写；配合 --resume 可继续当前企业信息编辑页面。
save-business 填写并复核四项后点击 Save，返回支付信息总览后停止。
select-card 单独选择 Debit or credit card；配合 --resume 继续当前支付信息总览。
card-next 选择银行卡并点击当前总览的 Next，进入后续弹窗后停止。
fill-card 单独填写当前银行卡表单；--resume 继续已打开表单。
Name on card 使用本次环境的当前资料名称，忽略推送中的姓名。
卡号、有效期、CVV 通过 --card-data-stdin 从标准输入读取 JSON 对象，不放进命令行参数或日志。
正式字段通过 --push-data-stdin 读取完整 JSON 对象；code 拼接 payment_account_id 和 asset_id。
国家固定美国、货币固定美元。GMT/UTC 偏移相同即可，不限制城市；选择第一个可用候选。
profile-name 单独测试头像面板读取；不输出姓名。
增加 --action open 仅打开页面；inspect-location 只识别三项。
增加 --action get-started 执行已实现的绑卡入口步骤。
增加 --action edit-location 执行至地区和币种编辑入口；--resume 继续已打开的页面。
asset_id、business_id 来自推送任务；手动测试时通过命令行传入。
"""

import argparse
import json
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urljoin

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from shared.adspower import connect_environment
from billing.location import (LOCATION_FIELD_MAP, BillingLocationReview, set_location_settings,
                              location_targets, read_location_settings, set_location_and_next)
from billing.business_info import (BUSINESS_FIELD_MAP, business_info_targets,
                                   set_business_info, set_business_info_and_save)
from billing.payment_method import select_card_payment_method, select_card_and_next, click_card_payment_next
from billing.card_details import (CARD_FIELD_MAP, CARD_PUSH_FIELD_MAP, card_details_targets,
                                 fill_card_details, fill_card_details_save_and_done, click_card_save, click_card_done)
from billing.profile import read_selected_profile_name
from billing.card_default import set_card_as_default
from billing.push_payload import push_to_binding_parameters, binding_environment_id
from billing.test_log import emit as print, enable_file_logging


DEFAULT_ENVIRONMENT_ID = "example-environment"
SECOND_CARD_PROCESSING_TIMEOUT = 120
BILLING_DETAILS_URL = "https://business.facebook.com/latest/billing_hub/accounts/details/"
BILLING_FEATURES = {
    "1": {"name": "绑卡"},
    "2": {"name": "换卡"},
}


class BindingFlowNotConfigured(RuntimeError):
    """绑定流程的页面、操作步骤及成功判定尚未配置。"""


class BindingStepUncertain(RuntimeError):
    """当前页面或已点击步骤的结果需要核查。"""


def build_billing_url(parameters):
    """拼接账单详情路径；兼容旧两个 ID，并支持 payment_account_id。"""
    if not isinstance(parameters, dict):
        raise ValueError("账单任务参数必须为对象")
    identifiers = {}
    fields = (("payment_account_id", "asset_id", "business_id")
              if "payment_account_id" in parameters else ("asset_id", "business_id"))
    for field in fields:
        value = parameters.get(field)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError(f"{field} 必须为正整数形式的 ID")
        text = str(value).strip()
        if not 1 <= len(text) <= 32 or not text.isascii() or not text.isdecimal() or int(text) <= 0:
            raise ValueError(f"{field} 必须为 1-32 位正整数形式的 ID")
        identifiers[field] = text
    return f"{BILLING_DETAILS_URL}?{urlencode(identifiers)}"


def billing_page_matches(page, parameters):
    """允许额外页面参数，但任务提供的各个账户 ID 必须一致。"""
    expected = urlsplit(build_billing_url(parameters))
    actual = urlsplit(page.url)
    expected_query, actual_query = parse_qs(expected.query), parse_qs(actual.query)
    return (actual.scheme == expected.scheme and actual.netloc == expected.netloc
            and actual.path == expected.path
            and all(actual_query.get(field) == expected_query[field]
                    for field in expected_query))


def payment_methods_url_matches(url, parameters):
    """校验支付方式导航的域名、路径及本任务全部账户 ID。"""
    expected = urlsplit(build_billing_url(parameters))
    actual = urlsplit(url)
    expected_query, actual_query = parse_qs(expected.query), parse_qs(actual.query)
    return (actual.scheme == expected.scheme and actual.netloc == expected.netloc
            and actual.path.rstrip("/") == "/latest/billing_hub/payment_methods"
            and all(actual_query.get(field) == expected_query[field] for field in expected_query))


def click_payment_methods_navigation(page, parameters, timeout=30, check_get_started=True):
    """没有 Get started 时点击唯一匹配当前任务的导航链接一次。"""
    if not billing_page_matches(page, parameters):
        raise BindingStepUncertain("当前页面不是本任务指定的账单账户页面")
    try:
        # 使用链接角色、可访问名称和账户 URL，兼容动态 aria-labelledby。
        links = page.get_by_role("link", name="Payment methods", exact=True).and_(page.locator(":visible"))
        matched = [link for link in links.all()
                   if payment_methods_url_matches(urljoin(page.url, link.get_attribute("href") or ""), parameters)]
        if len(matched) != 1:
            raise BindingStepUncertain("无法唯一识别当前任务对应的 Payment methods 导航链接")
        link = matched[0]
        if not link.is_enabled() or link.get_attribute("aria-disabled") == "true":
            raise BindingStepUncertain("Payment methods 导航链接不可操作，停止点击")
        # 再确认入口没有出现，避免在页面晚加载时走错分支。
        if check_get_started and page.get_by_role("button", name="Get started", exact=True).and_(page.locator(":visible")).count():
            return "get_started_appeared"
        if page.get_by_role("dialog").and_(page.locator(":visible")).count():
            raise BindingStepUncertain("当前有可见弹窗，停止切换 Payment methods")
        try:
            link.click(timeout=timeout * 1000)
            page.wait_for_url(lambda url: payment_methods_url_matches(str(url), parameters),
                              wait_until="domcontentloaded", timeout=timeout * 1000)
        except PlaywrightError:
            raise BindingStepUncertain("Payment methods 已尝试点击，页面跳转结果不确定；停止且不重复点击") from None
        if not payment_methods_url_matches(page.url, parameters):
            raise BindingStepUncertain("Payment methods 跳转后的账户不一致，停止操作")
    except PlaywrightError:
        raise BindingStepUncertain("Payment methods 导航控件无法确认，停止操作") from None
    prefix = "未检测到 Get started；" if check_get_started else "第二种情况："
    print(f"{prefix}已点击当前任务的 Payment methods 导航并确认页面跳转。", flush=True)
    return "payment_methods_opened"


def click_add_payment_method(page, parameters, timeout=30):
    """第二种流程：在当前任务支付方式页点击添加一次，确认添加弹窗后停止。"""
    if not payment_methods_url_matches(page.url, parameters):
        raise BindingStepUncertain("当前页面不是本任务指定的 Payment methods 页面")
    deadline = time.monotonic() + timeout
    try:
        button = page.get_by_role("button", name="Add payment method", exact=True).and_(page.locator(":visible"))
        while True:
            if not payment_methods_url_matches(page.url, parameters):
                raise BindingStepUncertain("等待 Add payment method 期间账户页面发生变化，停止操作")
            if page.get_by_role("dialog").and_(page.locator(":visible")).count():
                raise BindingStepUncertain("点击 Add payment method 前已有可见弹窗，停止操作")
            count = button.count()
            if count > 1:
                raise BindingStepUncertain("可见 Add payment method 按钮不唯一，停止点击")
            if count == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true" \
                    and button.get_attribute("aria-busy") != "true":
                break
            if time.monotonic() >= deadline:
                raise BindingStepUncertain("未等到唯一可见且启用的 Add payment method 按钮")
            time.sleep(0.1)
        try:
            button.click(timeout=timeout * 1000)
            outcome = page.wait_for_function(r"""() => {
                const visible=e=>{
                    const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                    return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
                        && s.display!=='none' && s.visibility!=='hidden';
                };
                const clean=text=>(text||'').replace(/\s+/g,' ').trim();
                const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
                const roots=dialogs.filter(e=>!dialogs.some(child=>child!==e && e.contains(child)));
                if(roots.length>1) return 'ambiguous_dialog';
                if(roots.length!==1) return false;
                const root=roots[0];
                const hasTitle=Array.from(root.querySelectorAll('h1,h2,h3,[role="heading"],span,div')).some(e=>
                    visible(e) && ['Add payment method','Add payment information'].includes(clean(e.innerText)));
                if(!hasTitle) return false;
                if(Array.from(root.querySelectorAll('[role="alert"],[aria-invalid="true"]')).some(e=>
                    visible(e) && (e.getAttribute('aria-invalid')==='true' || clean(e.innerText))))
                    return 'validation_error';
                return 'add_payment_method_dialog_opened';
            }""", timeout=timeout * 1000)
            try:
                status = outcome.json_value()
            finally:
                outcome.dispose()
        except PlaywrightError:
            raise BindingStepUncertain("Add payment method 已尝试点击，添加弹窗未确认；停止且不重复点击，待核查") from None
        if not payment_methods_url_matches(page.url, parameters):
            raise BindingStepUncertain("Add payment method 点击后账户页面发生变化，停止待核查")
        if status != "add_payment_method_dialog_opened":
            raise BindingStepUncertain("Add payment method 已点击，但弹窗不唯一或存在校验错误；停止且不重复点击，待核查")
    except PlaywrightError:
        raise BindingStepUncertain("Add payment method 控件或页面无法确认，停止操作") from None
    print("已点击 Add payment method 一次，并确认添加支付方式弹窗出现；尚未填写或提交。", flush=True)
    return status


def bind_bank_card_feature_one(page, parameters, timeout=30, absence_wait=5):
    """优先 Get started；稳定缺失后进入 Payment methods，保留第二种流程页面。"""
    if not billing_page_matches(page, parameters):
        raise BindingStepUncertain("当前页面不是本任务指定的账单账户页面")

    # 使用按钮角色和文字，忽略动态样式类及隐藏的同名控件。
    button = page.get_by_role("button", name="Get started", exact=True).and_(page.locator(":visible"))
    deadline = time.monotonic() + timeout
    absent_since = time.monotonic()
    while True:
        if not billing_page_matches(page, parameters):
            raise BindingStepUncertain("入口检测期间账户页面发生变化，停止操作")
        count = button.count()
        if count > 1:
            raise BindingStepUncertain("无法确定唯一可见的 Get started 按钮")
        if count == 1:
            absent_since = time.monotonic()
            if button.is_enabled() and button.get_attribute("aria-disabled") != "true":
                break
        elif time.monotonic() - absent_since >= absence_wait:
            step = click_payment_methods_navigation(page, parameters, timeout)
            if step != "get_started_appeared":
                return step
            absent_since = time.monotonic()
        if time.monotonic() >= deadline:
            raise BindingStepUncertain("入口检测超时，未等到可操作的 Get started，停止操作")
        time.sleep(0.1)
    button.click(timeout=timeout * 1000)
    print("已点击 Get started，等待页面进入下一步。", flush=True)
    # 下一步出现可见弹窗，或入口按钮消失，均表示页面已响应点击。
    page.wait_for_function(r"""() => {
        const visible = e => {
            const r = e.getBoundingClientRect(), s = getComputedStyle(e);
            return !e.closest('[hidden],[aria-hidden="true"]') && r.width > 0 && r.height > 0
                && s.display !== 'none' && s.visibility !== 'hidden';
        };
        const dialog = Array.from(document.querySelectorAll('[role="dialog"],dialog')).some(visible);
        const started = Array.from(document.querySelectorAll('button,[role="button"]'))
            .some(e => visible(e) && (e.innerText || '').trim() === 'Get started');
        return dialog || !started;
    }""", timeout=15000)
    print("Get started 入口步骤已完成，页面已保留；尚未提交绑卡。", flush=True)
    return "get_started_clicked"


def edit_business_location_and_currency(page, parameters):
    """兼容直接打开编辑器，或从总览点击该区域的 Edit。"""
    if not billing_page_matches(page, parameters):
        raise BindingStepUncertain("当前页面不是本任务指定的账单账户页面")
    editor = page.get_by_role("dialog").and_(page.locator(":visible")).filter(
        has=page.get_by_text("Select location and currency", exact=True).and_(page.locator(":visible"))
    )
    heading = page.get_by_text("Business location and currency", exact=True).and_(page.locator(":visible"))
    deadline = time.monotonic() + 30
    while True:
        if editor.count() > 1:
            raise BindingStepUncertain("地区编辑弹窗不唯一，停止操作")
        if editor.count() == 1:
            if editor.get_by_text("Country/region", exact=True).and_(page.locator(":visible")).count() == 1 \
                    and editor.get_by_text("Set time zone", exact=True).and_(page.locator(":visible")).count() == 1:
                print("Get started 已直接打开地区编辑，继续复核三项设置，无需点击 Edit。", flush=True)
                return "location_editor_already_open"
        elif heading.count():
            break
        if time.monotonic() >= deadline:
            raise BindingStepUncertain("未识别到地区编辑器或 Business location and currency 总览区域")
        time.sleep(0.1)
    if heading.count() != 1:
        raise BindingStepUncertain("无法确定唯一的 Business location and currency 区域")
    # 从标题向上寻找最近的、包含 Edit 按钮的区域，避免点击其他部分的 Edit。
    section = heading.locator(
        "xpath=ancestor::div[.//*[@role='button' and normalize-space(.)='Edit'] "
        "or .//button[normalize-space(.)='Edit']][1]"
    )
    button = section.get_by_role("button", name="Edit", exact=True).and_(page.locator(":visible"))
    button.wait_for(state="visible", timeout=30000)
    if button.count() != 1:
        raise BindingStepUncertain("该区域的 Edit 按钮不唯一，停止点击")
    button.click(timeout=30000)
    print("已点击 Business location and currency 区域的 Edit，保留页面；尚未保存设置。", flush=True)
    return "location_edit_clicked"


def bind_bank_card_feature_two(page, parameters):
    """换卡入口；page 为浏览器页面，parameters 为运行参数。"""
    raise BindingFlowNotConfigured("换卡功能尚未实现，等待操作步骤和成功判定。")


def edit_business_and_tax_info(page, parameters, timeout=15):
    """点击支付信息弹窗中企业和税务信息区域的 Edit，等待原区域退出。"""
    if not billing_page_matches(page, parameters):
        raise BindingStepUncertain("当前页面不是本任务指定的账单账户页面")
    dialog = page.get_by_role("dialog").and_(page.locator(":visible")).filter(
        has=page.get_by_text("Add payment information", exact=True).and_(page.locator(":visible"))
    )
    dialog.first.wait_for(state="visible", timeout=timeout * 1000)
    if dialog.count() != 1:
        raise BindingStepUncertain("无法确定唯一的 Add payment information 弹窗")
    heading = dialog.get_by_text("Business and tax info", exact=True).and_(page.locator(":visible"))
    heading.first.wait_for(state="visible", timeout=timeout * 1000)
    if heading.count() != 1:
        raise BindingStepUncertain("无法确定唯一的 Business and tax info 区域")
    section = heading.locator(
        "xpath=ancestor::div[.//*[@role='button' and normalize-space(.)='Edit'] "
        "or .//button[normalize-space(.)='Edit']][1]"
    )
    # 缺失目标 Edit 时不能向上扩大范围，误选其他区域的 Edit。
    if section.count() != 1 or section.get_by_text("Business location and currency", exact=True).count() \
            or section.get_by_text("Add payment method", exact=True).count():
        raise BindingStepUncertain("企业和税务信息的 Edit 无法限定到独立区域")
    button = section.get_by_role("button", name="Edit", exact=True).and_(page.locator(":visible"))
    deadline = time.monotonic() + timeout
    while True:
        if button.count() != 1:
            raise BindingStepUncertain("企业和税务信息区域的可见 Edit 按钮不唯一")
        if button.is_enabled() and button.get_attribute("aria-disabled") != "true":
            break
        if time.monotonic() >= deadline:
            raise BindingStepUncertain("企业和税务信息的 Edit 按钮未启用")
        time.sleep(0.1)
    original_section = section.element_handle()
    try:
        button.click(timeout=timeout * 1000)
        page.wait_for_function(r"""e => {
            if (!e.isConnected) return true;
            const r=e.getBoundingClientRect(), s=getComputedStyle(e);
            return !!e.closest('[hidden],[aria-hidden="true"]') || r.width===0 || r.height===0
                || s.display==='none' || s.visibility==='hidden';
        }""", arg=original_section, timeout=timeout * 1000)
    except Exception as exc:
        raise BindingStepUncertain("企业和税务信息 Edit 的点击结果不确定，停止且不重复点击") from exc
    finally:
        if original_section is not None:
            original_section.dispose()
    print("已点击 Business and tax info 的 Edit；原区域已退出，保留页面等待后续步骤。", flush=True)
    return "business_tax_edit_clicked"


def open_billing_pages(environment_id, feature, parameters, action=None, resume=False, save_card=False, entry_mode="auto"):
    """通过 Local API 打开环境，再使用原登录上下文加载账单页面。"""
    target = BILLING_FEATURES[feature]
    action = action or ("bind-flow" if feature == "1" else "open")
    if entry_mode not in ("auto", "second"):
        raise ValueError("测试流程必须为 auto 或 second")
    if entry_mode == "second" and (feature != "1" or action != "bind-flow" or resume):
        raise ValueError("第二种情况测试需使用完整流程，并从账单账户页开始")
    # 在打开环境前校验推送参数，绑卡和换卡都使用同一个拼接规则。
    url = build_billing_url(parameters)
    parameters = dict(parameters)
    if action in ("set-location", "location-next", "bind-flow"):
        location_targets(parameters)
    if action in ("bind-flow", "fill-business", "save-business"):
        business_info_targets(parameters)
    if action in ("bind-flow", "fill-card"):
        card_details_targets(parameters, require_name=False)
    failed = False
    print("正在启动 Playwright 浏览器连接驱动。", flush=True)
    with sync_playwright() as playwright:
        # 本脚本保留环境，不调用 browser.close 或 AdsPower stop。
        print("连接驱动已就绪，正在通过 AdsPower 获取环境并连接控制通道；连接失败时会等待重试。", flush=True)
        browser, context = connect_environment(playwright, environment_id, set())
        print(f"已连接 AdsPower 环境：{environment_id}", flush=True)
        matching_pages = [item for item in context.pages
                          if not item.is_closed() and billing_page_matches(item, parameters)]
        if resume and len(matching_pages) != 1:
            raise BindingStepUncertain("继续操作需要唯一的目标账户页面")
        page = matching_pages[0] if matching_pages else None
        if page is None:
            page = context.new_page()
        try:
            response = None if resume else page.goto(url, wait_until="domcontentloaded", timeout=45000)
            location = urlsplit(page.url)
            # 不输出页面内容、输入值或导航 URL 的查询参数。
            status = response.status if response is not None else "继续当前页面" if resume else "无响应状态"
            print(f"{target['name']}页面已加载；HTTP={status}；"
                  f"当前页面={location.scheme}://{location.netloc}{location.path}", flush=True)
            if response is not None and response.status >= 400:
                failed = True
            elif action in ("get-started", "edit-location", "inspect-location", "set-location", "location-next", "bind-flow", "edit-tax", "fill-business", "save-business", "select-card", "card-next", "fill-card", "profile-name"):
                if not billing_page_matches(page, parameters):
                    raise BindingStepUncertain("当前页面不是本任务指定的账单账户页面")
                if action in ("bind-flow", "fill-card", "profile-name"):
                    if resume:
                        # 编辑弹窗可能遮挡头像；使用同环境临时页读取，保留原表单。
                        profile_page = context.new_page()
                        try:
                            profile_response = profile_page.goto(url, wait_until="domcontentloaded", timeout=45000)
                            if profile_response is not None and profile_response.status >= 400:
                                raise BindingStepUncertain("资料读取页面加载失败")
                            if not billing_page_matches(profile_page, parameters):
                                raise BindingStepUncertain("资料读取页面不是本次账单账户")
                            name = read_selected_profile_name(profile_page)
                        finally:
                            profile_page.close()
                    else:
                        name = read_selected_profile_name(page)
                    parameters[CARD_FIELD_MAP["name_on_card"]] = name
                    print("已获取当前环境选中资料的姓名并关闭面板；未切换资料。", flush=True)
                if action != "profile-name" and (action == "get-started" or not resume):
                    if entry_mode == "second":
                        print("已选择第二种情况换卡测试，进入 Payment methods 流程。", flush=True)
                        entry_step = click_payment_methods_navigation(page, parameters, check_get_started=False)
                        if entry_step != "payment_methods_opened":
                            raise BindingStepUncertain("第二种情况入口未确认，停止操作")
                    else:
                        entry_step = bind_bank_card_feature_one(page, parameters)
                    if entry_step == "payment_methods_opened":
                        click_add_payment_method(page, parameters)
                        method = select_card_payment_method(page)
                        print(f"第二种情况 Debit or credit card 已确认选中；本次选择点击={method['clicked']}。", flush=True)
                        click_card_payment_next(page)
                        print("第二种情况 Next 已点击一次，并确认进入银行卡填写弹窗。", flush=True)
                        if action in ("bind-flow", "fill-card"):
                            details = fill_card_details(page, parameters)
                            print(f"第二种情况银行卡信息已填写并复核；已调整字段={details['changed']}。", flush=True)
                            if save_card:
                                print("第二种情况开始提交银行卡 Save 一次。", flush=True)
                                submission = click_card_save(page, parameters,
                                                             result_timeout=SECOND_CARD_PROCESSING_TIMEOUT)
                                print("第二种情况银行卡 Save 已点击一次并确认页面响应；等待本次提交的 Done。", flush=True)
                                click_card_done(page, submission,
                                                ready_timeout=SECOND_CARD_PROCESSING_TIMEOUT)
                                print("第二种情况 Done 已点击一次并确认界面退出；开始核对目标卡尾号及有效期并设置默认卡。", flush=True)
                                default_result = set_card_as_default(page, parameters,
                                                                     loading_timeout=SECOND_CARD_PROCESSING_TIMEOUT)
                                if not default_result.get('default_confirmed') or not default_result.get('other_defaults_cleared'):
                                    raise BindingStepUncertain("默认卡的最终标记未确认，停止待核查")
                                if default_result['confirmation_clicked']:
                                    print("第二种情况默认卡确认及成功提示 Done 已各点击一次，弹窗已关闭；目标卡尾号和有效期匹配，Default 标记已确认，其他卡默认标记已消失，换卡成功。", flush=True)
                                else:
                                    print("目标卡尾号和有效期匹配且已是唯一 Default，跳过重复设置；换卡结果已确认，页面已保留。", flush=True)
                            else:
                                print("第二种情况填写步骤已完成；未点击银行卡 Save，保留环境和页面供检查。", flush=True)
                        else:
                            print("第二种情况单独入口步骤已完成；保留银行卡填写弹窗，尚未填写或提交。", flush=True)
                        return 0
                if action not in ("get-started", "edit-tax", "fill-business", "save-business", "select-card", "card-next", "fill-card", "profile-name") and (action == "edit-location" or not resume):
                    edit_business_location_and_currency(page, parameters)
                if action == "inspect-location":
                    read_location_settings(page)
                    print("国家、货币、时区三个控件已识别；只读取，未选择或保存。", flush=True)
                elif action in ("set-location", "location-next", "bind-flow"):
                    flow = set_location_and_next if action in ("location-next", "bind-flow") else set_location_settings
                    result = flow(page, parameters)
                    print(f"三项设置完成：复核一致={result['matched']}；"
                          f"已调整项={result['changed']}。", flush=True)
                    if action in ("location-next", "bind-flow"):
                        print("已点击 Next 并退出地区编辑；保留后续页面，绑卡流程尚未完成。", flush=True)
                    else:
                        print("单独设置步骤已完成，未点击 Next。", flush=True)
                    if not result["matched"]:
                        failed = True
                if (action in ("bind-flow", "edit-tax") or (action in ("fill-business", "save-business") and not resume)) and not failed:
                    edit_business_and_tax_info(page, parameters)
                if action in ("bind-flow", "fill-business", "save-business") and not failed:
                    flow = set_business_info if action == "fill-business" else set_business_info_and_save
                    result = flow(page, parameters)
                    print(f"企业地址四项已填写并复核；已调整项={result['changed']}。", flush=True)
                    if action == "fill-business":
                        print("单独填写步骤已完成，未点击 Save。", flush=True)
                    else:
                        print("已点击 Save 并返回支付信息总览；页面已保留，绑卡流程尚未完成。", flush=True)
                if (action in ("bind-flow", "select-card", "card-next") or (action == "fill-card" and not resume)) and not failed:
                    flow = select_card_payment_method if action == "select-card" else select_card_and_next
                    result = flow(page)
                    print(f"Debit or credit card 已确认选中；本次选择点击={result['clicked']}。", flush=True)
                    if action == "select-card":
                        print("单独选择步骤已完成，未点击总览 Next。", flush=True)
                    else:
                        print("已点击总览 Next，支付方式总览已退出；保留后续弹窗，尚未填写或提交银行卡。", flush=True)
                if action in ("bind-flow", "fill-card") and not failed:
                    flow = fill_card_details_save_and_done if save_card else fill_card_details
                    if save_card:
                        print("开始填写并复核银行卡信息，通过后提交最终 Save 一次，再等待并点击 Done 一次。", flush=True)
                    result = flow(page, parameters)
                    print(f"银行卡信息及页面所需 ZIP code 已填写并复核；已调整字段={result['changed']}。", flush=True)
                    if save_card:
                        print("最终银行卡 Save 和后续 Done 已各点击一次，Done 界面已退出；最终绑卡结果待核查，页面已保留。", flush=True)
                    else:
                        print("未点击银行卡 Save。", flush=True)
        except Exception as exc:
            failed = True
            reason = str(exc) if isinstance(exc, (BillingLocationReview, BindingStepUncertain)) else type(exc).__name__
            print(f"{target['name']}流程未完成或步骤结果待核查：{reason}；保留页面供检查。", flush=True)
        print("环境和页面已保留。", flush=True)
    return 1 if failed else 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    enable_file_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-id",
                        help="AdsPower 环境 ID")
    parser.add_argument("--feature", choices=("1", "2"), default="1",
                        help="1 测试绑卡，2 测试换卡；地址均由本次任务参数拼接")
    parser.add_argument("--flow", choices=("auto", "second"), default="auto",
                        help="auto 自动识别入口；second 明确测试第二种情况，可配合 save-card 提交一次")
    parser.add_argument("--asset-id", help="本次推送任务的 asset_id")
    parser.add_argument("--business-id", help="本次推送任务的 business_id")
    parser.add_argument("--action", choices=("open", "get-started", "edit-location", "inspect-location", "set-location", "location-next", "bind-flow", "edit-tax", "fill-business", "save-business", "select-card", "card-next", "fill-card", "profile-name"),
                        help="绑卡默认执行至银行卡四项填写，停在银行卡 Save 之前；其他选项可分步测试")
    input_mode = parser.add_mutually_exclusive_group()
    input_mode.add_argument("--card-data-stdin", action="store_true", help="从标准输入读取卡号、有效期、CVV 的 JSON；姓名自动获取")
    input_mode.add_argument("--push-data-stdin", action="store_true", help="从标准输入读取完整绑卡推送 JSON；code 用于两个账户 ID")
    parser.add_argument("--country", help="兼容旧参数；账单国家固定美国")
    parser.add_argument("--currency", help="兼容旧参数；账单货币固定美元")
    parser.add_argument("--timezone", help="具体时区目标显示名；可用于明确推送偏移所对应的选项")
    parser.add_argument("--street-address-1", help="街道地址第一行目标值")
    parser.add_argument("--city", help="城市目标值")
    parser.add_argument("--state", help="州／省目标显示名")
    parser.add_argument("--zip-code", help="邮编目标文本，保留前导零")
    parser.add_argument("--resume", action="store_true", help="继续唯一的已打开账户页面，不重新导航")
    parser.add_argument("--save-card", action="store_true", help="两种情况均在填写复核后依次点击 Save、Done，各一次；最终结果待核查")
    args = parser.parse_args(argv)
    args.action = args.action or ("bind-flow" if args.feature == "1" else "open")
    if args.action != "open" and args.feature != "1":
        parser.error("这些操作步骤目前仅用于绑卡功能")
    if args.save_card and (args.feature != "1" or args.action not in ("bind-flow", "fill-card")):
        parser.error("save-card 仅用于绑卡的 bind-flow 或 fill-card")
    parameters = {"asset_id": args.asset_id, "business_id": args.business_id}
    push_data = {}
    if args.push_data_stdin:
        try:
            raw_push = sys.stdin.read(65537)
            if len(raw_push) > 65536:
                raise ValueError()
            push_data = json.loads(raw_push)
            parameters = push_to_binding_parameters(push_data, args.business_id, args.timezone)
            if args.asset_id is not None and str(parameters["asset_id"]) != args.asset_id.strip():
                raise ValueError()
        except (ValueError, OSError, BillingLocationReview):
            parser.error("推送标准输入必须为有效且大小合规的 JSON 对象，账户参数须一致")
    parameters.update({LOCATION_FIELD_MAP[field]: getattr(args, field) for field in ("country", "currency", "timezone")
                       if getattr(args, field) is not None})
    parameters.update({BUSINESS_FIELD_MAP[field]: getattr(args, field) for field in BUSINESS_FIELD_MAP
                       if getattr(args, field) is not None})
    if args.card_data_stdin:
        try:
            raw_card = sys.stdin.read(65537)
            if len(raw_card) > 65536:
                raise ValueError()
            card_data = json.loads(raw_card)
            if not isinstance(card_data, dict):
                raise ValueError()
        except (ValueError, OSError):
            parser.error("银行卡标准输入必须为有效且大小合规的 JSON 对象")
        parameters.update({key: card_data[key] for key in CARD_PUSH_FIELD_MAP.values() if key in card_data})
    try:
        environment_id = binding_environment_id(push_data, args.environment_id, DEFAULT_ENVIRONMENT_ID)
        build_billing_url(parameters)
        if args.action in ("set-location", "location-next", "bind-flow"):
            location_targets(parameters)
        if args.action in ("bind-flow", "fill-business", "save-business"):
            business_info_targets(parameters)
        if args.action in ("bind-flow", "fill-card"):
            card_details_targets(parameters, require_name=False)
    except (ValueError, BillingLocationReview) as exc:
        parser.error(str(exc))
    try:
        return open_billing_pages(environment_id, args.feature, parameters, args.action, args.resume,
                                  save_card=args.save_card, entry_mode=args.flow)
    except Exception as exc:
        # 外部接口和浏览器异常可能携带敏感信息，只输出异常类型。
        print(f"环境连接未完成：{type(exc).__name__}；未执行绑卡或换卡操作。", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
