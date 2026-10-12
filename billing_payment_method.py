"""在支付信息总览中选择银行卡支付方式，确认选中后可继续 Next。"""

import time

from playwright.sync_api import Error as PlaywrightError
from billing_location import BillingLocationReview


class BillingPaymentMethodReview(BillingLocationReview):
    """支付方式控件或选择结果不明确，停止操作。"""


def _overview_dialog(page, timeout):
    dialog = page.get_by_role("dialog").and_(page.locator(":visible")).filter(
        has=page.get_by_text("Add payment information", exact=True).and_(page.locator(":visible"))
    ).filter(has=page.get_by_text("Add payment method", exact=True).and_(page.locator(":visible")))
    dialog.first.wait_for(state="visible", timeout=timeout * 1000)
    if dialog.count() != 1:
        raise BillingPaymentMethodReview("无法确定唯一的支付信息总览弹窗")
    return dialog


def _card_controls(page, timeout):
    dialog = _overview_dialog(page, timeout)
    label = dialog.get_by_text("Debit or credit card", exact=True).and_(page.locator(":visible"))
    label.first.wait_for(state="visible", timeout=timeout * 1000)
    if label.count() != 1:
        raise BillingPaymentMethodReview("银行卡支付方式文字不唯一")
    # 用户提供的 DOM 是整行 role=button，右侧嵌套 role=radio。
    row = label.locator("xpath=ancestor::*[@role='button' or self::button][1]")
    if row.count() != 1 or row.get_by_text("PayPal", exact=True).count() \
            or row.get_by_text("Online banking", exact=True).count():
        raise BillingPaymentMethodReview("无法将银行卡支付方式限定到独立可点击行")
    radio = row.get_by_role("radio").and_(page.locator(":visible"))
    if radio.count() != 1:
        raise BillingPaymentMethodReview("银行卡行中的可见单选框不唯一")
    checked = radio.get_attribute("aria-checked")
    if checked not in ("true", "false"):
        raise BillingPaymentMethodReview("银行卡单选框缺少明确选中状态")
    return row, radio, checked == "true"


def select_card_payment_method(page, timeout=15):
    """已选中则跳过；未选中时只点击银行卡行一次并复核。"""
    deadline = time.monotonic() + timeout
    try:
        while True:
            row, radio, selected = _card_controls(page, timeout)
            if selected:
                return {"selected": True, "clicked": False}
            if row.is_enabled() and radio.is_enabled() \
                    and row.get_attribute("aria-disabled") != "true" \
                    and radio.get_attribute("aria-disabled") != "true":
                break
            if time.monotonic() >= deadline:
                raise BillingPaymentMethodReview("银行卡支付方式未启用，停止选择")
            time.sleep(0.1)
        row.click(timeout=timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            _, _, selected = _card_controls(page, timeout)
            if selected:
                return {"selected": True, "clicked": True}
            if time.monotonic() >= deadline:
                raise BillingPaymentMethodReview("银行卡支付方式点击后未确认选中，停止且不重复点击")
            time.sleep(0.1)
    except PlaywrightError as exc:
        raise BillingPaymentMethodReview("银行卡支付方式控件或点击结果不确定，停止且不重复点击") from exc


PAYMENT_NEXT_TRANSITION = r"""() => {
    const visible = e => {
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean = text => (text || '').replace(/\s+/g,' ').trim();
    const hasText = (root,text) => Array.from(root.querySelectorAll('h1,h2,h3,span,div'))
        .some(e => visible(e) && clean(e.innerText)===text);
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
    if(dialogs.some(e=>hasText(e,'Add payment information') && hasText(e,'Add payment method'))) return false;
    const roots=dialogs.filter(e=>!dialogs.some(child=>child!==e && e.contains(child)));
    // 确认进入已知银行卡详情弹窗，不能据此认定绑卡成功。
    return roots.length===1 && hasText(roots[0],'Debit or credit card') && hasText(roots[0],'Card details');
}"""


def click_card_payment_next(page, timeout=15):
    """银行卡确认选中后，仅点击当前总览中唯一可见且启用的 Next 一次。"""
    deadline = time.monotonic() + timeout
    try:
        while True:
            _, _, selected = _card_controls(page, timeout)
            if not selected:
                raise BillingPaymentMethodReview("银行卡支付方式未选中，停止点击总览 Next")
            dialog = _overview_dialog(page, timeout)
            button = dialog.get_by_role("button", name="Next", exact=True).and_(page.locator(":visible"))
            count = button.count()
            if count > 1:
                raise BillingPaymentMethodReview("支付信息总览中的 Next 按钮不唯一")
            if count == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true":
                break
            if time.monotonic() >= deadline:
                raise BillingPaymentMethodReview("未等到唯一可见且启用的总览 Next 按钮")
            time.sleep(0.1)
        button.click(timeout=timeout * 1000)
        page.wait_for_function(PAYMENT_NEXT_TRANSITION, timeout=timeout * 1000)
    except PlaywrightError as exc:
        raise BillingPaymentMethodReview("总览 Next 点击或页面转换结果不确定，停止且不重复点击") from exc
    return "payment_method_overview_exited"


def select_card_and_next(page, timeout=15):
    result = select_card_payment_method(page, timeout)
    result["next_step"] = click_card_payment_next(page, timeout)
    return result
