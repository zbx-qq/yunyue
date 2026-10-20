"""账号中心 Next 后的单次 Done 点击；不推断双重验证启用结果。"""
import re

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.security_navigation import TwoFactorNavigationReviewRequired
from account_creation.totp_setup import TotpKeyReviewRequired, _guard
from account_creation.two_factor_dom import active_elements
from account_creation.api_diagnostics import attach_diagnostic


class TotpDoneReviewRequired(TwoFactorNavigationReviewRequired):
    """Done 窗口或点击结果需要人工核查。"""


def confirm_totp_success(page, full_name, *, timeout_ms=30000):
    """确认本页已完成 Next 点击后，核对账号弹窗并单次点击 Done 后返回。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise TotpDoneReviewRequired('缺少账号姓名，未核查 Done')
    reason = 'page_changed'
    try:
        _guard(page)
        reason = 'modal_not_unique'
        heading = page.get_by_role('heading', name='Two-factor authentication is on', exact=True).filter(visible=True)
        dialog = page.get_by_role('dialog').filter(visible=True).filter(has=heading)
        expect(dialog).to_have_count(1, timeout=timeout_ms)
        expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
        expect(dialog.get_by_role('heading', name='Two-factor authentication is on', exact=True)
               .filter(visible=True)).to_have_count(1, timeout=timeout_ms)
        account_name = re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split())
                                  + r'\s*[•·]\s*Facebook\s*$', re.I)
        reason = 'account_not_ready'
        expect(active_elements(dialog.get_by_text(account_name))).to_have_count(1, timeout=timeout_ms)
        reason = 'success_copy'
        expect(active_elements(dialog.get_by_text(
            "We'll ask for a code from this authentication app to confirm it's you when logging in from an unrecognized device.",
            exact=True))).to_have_count(1, timeout=timeout_ms)
        # 不在前序输入页点击同名按钮。
        reason = 'prior_controls'
        expect(active_elements(dialog.get_by_label('Enter code', exact=True))).to_have_count(0, timeout=timeout_ms)
        expect(active_elements(dialog.locator('input[type="password"], input[aria-invalid="true"]'))
               ).to_have_count(0, timeout=timeout_ms)
        for label in ('Next', 'Copy key'):
            expect(dialog.get_by_role('button', name=label, exact=True).filter(visible=True)).to_have_count(
                0, timeout=timeout_ms)
        button = dialog.get_by_role('button', name='Done', exact=True).filter(visible=True)
        reason = 'done_not_ready'
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        reason = 'page_changed'
        _guard(page)
        return button
    except (TotpKeyReviewRequired, PlaywrightError, AssertionError, ValueError):
        raise attach_diagnostic(TotpDoneReviewRequired('Done 弹窗、账号或点击结果未能确认，请查看保留页面；不会重复点击'),
                                'totp_success', reason) from None


def click_totp_setup_done(page, full_name, *, timeout_ms=30000, before_action=None):
    if getattr(page, '_yunyue_totp_done_attempted', False):
        raise TotpDoneReviewRequired('本页已尝试点击 Done，请核查保留页面；不会重复点击')
    if getattr(page, '_yunyue_totp_next_clicked', False) is not True:
        raise TotpDoneReviewRequired('Next 尚未确认点击，未继续 Done')
    button = confirm_totp_success(page, full_name, timeout_ms=timeout_ms)
    if before_action:
        before_action()
    setattr(page, '_yunyue_totp_done_attempted', True)
    try:
        button.click(timeout=timeout_ms)
    except PlaywrightError:
        raise TotpDoneReviewRequired('Done 点击未能确认，请核查保留页面') from None
    setattr(page, '_yunyue_totp_done_clicked', True)
    return 'clicked'
