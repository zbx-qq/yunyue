"""只读提取当前账号的 TOTP 设置密钥；不复制、保存、生成验证码或绑定。"""
import base64
import binascii
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.security_navigation import TwoFactorNavigationReviewRequired, _center_url
from account_creation.two_factor_dom import active_elements


class TotpKeyReviewRequired(TwoFactorNavigationReviewRequired):
    """页面或密钥无法确认；异常文字不携带账号或密钥。"""


class TotpSetupKey:
    """仅在内存持有；默认展示隐藏内容，后续步骤需显式 reveal。"""
    __slots__ = ('_value',)

    def __init__(self, text):
        if not isinstance(text, str):
            raise TotpKeyReviewRequired('设置密钥格式无效，未继续')
        value = re.sub(r'\s+', '', text)
        if not value.isascii():
            raise TotpKeyReviewRequired('设置密钥格式无效，未继续')
        value = value.upper()
        if not re.fullmatch(r'[A-Z2-7]{16,128}', value):
            raise TotpKeyReviewRequired('设置密钥格式无效，未继续')
        try:
            decoded = base64.b32decode(value + '=' * (-len(value) % 8))
        except (binascii.Error, ValueError):
            raise TotpKeyReviewRequired('设置密钥编码无效，未继续') from None
        if base64.b32encode(decoded).decode('ascii').rstrip('=') != value:
            raise TotpKeyReviewRequired('设置密钥编码无效，未继续')
        self._value = value

    def reveal(self):
        return self._value

    def __repr__(self):
        return 'TotpSetupKey(<redacted>)'

    __str__ = __repr__

    def __deepcopy__(self, memo):
        return self

    def __reduce_ex__(self, protocol):
        raise TypeError('设置密钥仅保留在内存中')


# 沿 Copy key 的少量祖先寻找其前一行的叶子 span；不扫描整个窗口或二维码。
ADJACENT_KEY_TEXT = r"""button => {
    const modal = button.closest('[role="dialog"]');
    const visible = e => !e.closest('[aria-hidden="true"]') && !!e.getClientRects().length &&
        !['hidden', 'collapse'].includes(getComputedStyle(e).visibility);
    let row = button;
    for (let depth = 0; row && row !== modal && depth < 4; depth++, row = row.parentElement) {
        const previous = row.previousElementSibling;
        if (!previous || !visible(previous) || previous.querySelector('button,input,textarea,svg,img,canvas,[role="button"]')) continue;
        const spans = previous.matches('span') ? [previous] : [...previous.querySelectorAll('span')];
        const texts = spans.filter(e => visible(e) && !e.querySelector('span')).map(e => e.innerText.trim()).filter(Boolean);
        if (texts.length) return texts;
    }
    return [];
}"""


def _guard(page):
    if not _center_url(page.url):
        raise TotpKeyReviewRequired('当前不是预期账号中心页面，未读取设置密钥')
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'/login', '/login.php', '/recover'} or path.startswith(('/login/', '/checkpoint', '/challenge')):
        raise TotpKeyReviewRequired('当前页面需要登录或验证，未读取设置密钥')


def read_totp_setup_key(page, full_name, *, timeout_ms=30000):
    """核对当前账号后返回隐藏展示的密钥对象；页面不发生点击或其他变更。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise TotpKeyReviewRequired('缺少设置账号核对姓名，未读取密钥')
    try:
        _guard(page)
        title = active_elements(page.get_by_text('Instructions for setup', exact=True))
        dialog = page.get_by_role('dialog').filter(visible=True).filter(has=title)
        expect(dialog).to_have_count(1, timeout=timeout_ms)
        expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
        account_name = re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split())
                                  + r'\s*[•·]\s*Facebook\s*$', re.I)
        account = active_elements(dialog.get_by_text(account_name))
        expect(account).to_have_count(1, timeout=timeout_ms)
        copy_button = dialog.get_by_role('button', name='Copy key', exact=True).filter(visible=True)
        expect(copy_button).to_have_count(1, timeout=timeout_ms)
        expect(copy_button).to_be_enabled(timeout=timeout_ms)
        expect(dialog.get_by_role('button', name='Enter code', exact=True).filter(visible=True)).to_have_count(
            1, timeout=timeout_ms)
        _guard(page)
        candidates = copy_button.evaluate(ADJACENT_KEY_TEXT)
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise TotpKeyReviewRequired('Copy key 相邻密钥文字缺失或不唯一，请查看保留页面')
        key = TotpSetupKey(candidates[0])
        _guard(page)
        return key
    except (PlaywrightError, AssertionError, ValueError):
        raise TotpKeyReviewRequired('设置弹窗、账号或密钥未能确认，请查看保留页面；不会继续绑定') from None
