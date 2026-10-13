"""第三种：按尾号设置目标默认卡，关闭提示并核查最终 Default 标记。"""

import re
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import Error as PlaywrightError
from billing.location import BillingLocationReview
from billing.push_payload import push_environment_ids
from billing.card_default import DEFAULT_MENU_SCAN, DEFAULT_CONFIRMATION_SCAN, DEFAULT_SUCCESS_SCAN
from billing.result_protocol import return_fields


class CardCheckReview(RuntimeError):
    """页面或账户不明确，不能把读取失败判为没有目标卡。"""


class CardCheckValidation(ValueError):
    pass


class CardMenuReview(CardCheckReview):
    """已找到目标尾号，菜单步骤需要核查；不能换环境重复点击。"""

    def __init__(self, message, click_attempted=False, default_click_attempted=False,
                 confirmation_click_attempted=False, done_click_attempted=False):
        super().__init__(message)
        self.click_attempted = click_attempted
        self.default_click_attempted = default_click_attempted
        self.confirmation_click_attempted = confirmation_click_attempted
        self.done_click_attempted = done_click_attempted


class CardDefaultReview(CardMenuReview):
    """Done 已关闭，最终默认标记仍需核查；绝不重新提交操作。"""

    def __init__(self, message):
        super().__init__(message, True, True, True, True)


def _identifier(value):
    text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ''
    if not 1 <= len(text) <= 32 or not text.isascii() or not text.isdecimal() or int(text) <= 0:
        raise CardCheckValidation('code 和 bm_code 必须是正整数形式的账户 ID')
    return text


def check_parameters(payload):
    """仅保留核对需要的字段；完整卡号及 CVV 不进入队列。"""
    if not isinstance(payload, dict):
        raise CardCheckValidation('data 必须是任务对象')
    account, business = _identifier(payload.get('code')), _identifier(payload.get('bm_code'))
    for alias, expected in (('asset_id', account), ('payment_account_id', account), ('business_id', business)):
        if alias in payload and _identifier(payload[alias]) != expected:
            raise CardCheckValidation('账户 ID 字段存在冲突')
    card = payload.get('card_no')
    tail = payload.get('last4', payload.get('card_last4'))
    if 'last4' in payload and 'card_last4' in payload and payload['last4'] != payload['card_last4']:
        raise CardCheckValidation('last4 与 card_last4 不一致')
    if card is not None:
        if not isinstance(card, str) or len(card) > 80 or not re.fullmatch(r'[0-9*Xx -]+', card):
            raise CardCheckValidation('card_no 必须为完整卡号或脱敏卡号文本')
        number = re.sub(r'[ -]', '', card)
        if not 12 <= len(number) <= 19:
            raise CardCheckValidation('card_no 位数无效')
        if not re.fullmatch(r'[0-9]{4}', number[-4:]):
            raise CardCheckValidation('card_no 必须保留四位数字尾号')
        if re.search(r'[*Xx]', number) and tail is None:
            raise CardCheckValidation('脱敏 card_no 必须同时提供 last4')
        if tail is not None and tail != number[-4:]:
            raise CardCheckValidation('card_no 与 card_last4 不一致')
        tail = number[-4:]
    if not isinstance(tail, str) or not re.fullmatch(r'[0-9]{4}', tail):
        raise CardCheckValidation('请提供 card_no 或四位数字文本 card_last4')
    try:
        environments = push_environment_ids(payload)
    except (ValueError, BillingLocationReview):
        raise CardCheckValidation('environment_ids 必须是有效且不重复的非空数组') from None
    result = dict(asset_id=account, payment_account_id=account, business_id=business,
                  last4=tail, environment_ids=environments)
    fields = return_fields(payload)
    if fields:
        result['return_fields'] = fields
    if 'id' in payload:
        result['task_id'] = _identifier(payload['id'])
    return result


def payment_url(parameters):
    values = {key: _identifier(parameters.get(key))
              for key in ('asset_id', 'payment_account_id', 'business_id')}
    if values['asset_id'] != values['payment_account_id']:
        raise CardCheckValidation('账户参数不一致')
    return 'https://business.facebook.com/latest/billing_hub/payment_methods?' + urlencode(values)


def _check_url(page, parameters):
    expected, actual = urlsplit(payment_url(parameters)), urlsplit(page.url)
    wanted, supplied = parse_qs(expected.query), parse_qs(actual.query)
    if actual.scheme != expected.scheme or actual.netloc != expected.netloc \
            or actual.path.rstrip('/') != expected.path \
            or any(supplied.get(key) != value for key, value in wanted.items()):
        raise CardCheckReview('当前页面的支付账户与核对任务不一致')


CARD_TAIL_SCAN = r"""({account,last4}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const name=e=>e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'')
        .split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ') || e.innerText;
    if(Array.from(document.querySelectorAll('[role="dialog"],dialog')).some(visible))
        return {ready:false,reason:'dialog'};
    const scopes=Array.from(document.querySelectorAll('[data-pagelet="BillingHubPaymentMethodsBillableAccountCard"]')).filter(visible);
    if(scopes.length!==1) return {ready:false,reason:scopes.length?'ambiguous_account':'loading'};
    const scope=scopes[0];
    const tabs=Array.from(scope.querySelectorAll('[role="tab"]')).filter(e=>visible(e) && clean(name(e))==='Ad accounts');
    if(tabs.length!==1) return {ready:false,reason:tabs.length?'ambiguous_account':'loading'};
    if(tabs[0].getAttribute('aria-selected')!=='true') return {ready:false,reason:'wrong_tab'};
    const choices=Array.from(scope.querySelectorAll('[role="combobox"]')).filter(visible);
    if(choices.length!==1) return {ready:false,reason:choices.length?'ambiguous_account':'loading'};
    const selected=clean(name(choices[0])).match(/\(([0-9]+)\)$/);
    if(!selected) return {ready:false,reason:'loading'};
    if(selected[1]!==account) return {ready:false,reason:'wrong_account'};
    if(scope.closest('[aria-busy="true"]') || Array.from(scope.querySelectorAll('[aria-busy="true"],[role="progressbar"]')).some(visible))
        return {ready:false,reason:'loading'};
    if(Array.from(scope.querySelectorAll('[role="alert"]')).some(e=>visible(e) && clean(e.innerText)))
        return {ready:false,reason:'page_error'};
    const labels=Array.from(scope.querySelectorAll('[role="listitem"]')).filter(visible);
    const tails=labels.map(e=>clean(e.innerText).match(/^(?:Visa|Mastercard|Master Card|American Express|Amex|Discover|JCB|UnionPay|Diners Club)\s*(?:[·•*…]\s*){2,}([0-9]{4})$/i)?.[1]);
    // 不认识的卡片行不能被当作完整、已加载且未匹配的列表。
    if(tails.some(x=>!x)) return {ready:false,reason:'unrecognized_card'};
    const empty=Array.from(scope.querySelectorAll('span,div,p')).some(e=>visible(e) &&
        /^(?:You haven't added any payment methods\.?|No payment methods(?: added)?\.?)$/i.test(clean(e.innerText)));
    if(!tails.length && !empty) return {ready:false,reason:'loading'};
    return {ready:true,matched:tails.includes(last4),count:tails.length,signature:tails.slice().sort().join(',')};
}"""


def check_card_tail(page, parameters, timeout=120, settle_time=3):
    """目标出现即可通过；未匹配必须等待列表稳定，加载失败保持待核查。"""
    if not isinstance(parameters.get('last4'), str) or not re.fullmatch(r'[0-9]{4}', parameters['last4']):
        raise CardCheckValidation('目标尾号必须是四位数字文本')
    deadline = time.monotonic() + timeout
    stable_since, previous = None, None
    try:
        while True:
            _check_url(page, parameters)
            state = page.evaluate(CARD_TAIL_SCAN, {'account': parameters['asset_id'], 'last4': parameters['last4']})
            if state.get('reason') in ('ambiguous_account', 'wrong_tab', 'wrong_account', 'dialog', 'page_error'):
                raise CardCheckReview('页面账户、弹窗或加载结果无法确认，核对待核查')
            if state.get('ready'):
                if state['matched']:
                    return {'matched': True, 'status': 'matched', 'matching_card_count': state['signature'].split(',').count(parameters['last4'])}
                signature = state['signature']
                if previous != signature or stable_since is None:
                    previous, stable_since = signature, time.monotonic()
            else:
                stable_since, previous = None, None
            if time.monotonic() >= deadline:
                if state.get('ready') and stable_since is not None \
                        and time.monotonic() - stable_since >= settle_time:
                    return {'matched': False, 'status': 'not_matched', 'matching_card_count': 0}
                raise CardCheckReview('未能确认完整卡片列表，核对超时待核查')
            time.sleep(0.1)
    except PlaywrightError:
        raise CardCheckReview('卡片列表读取失败，核对待核查') from None


CARD_MORE_SCAN = r"""args => {
    const list=(""" + CARD_TAIL_SCAN + r""")(args);
    if(!list.ready || !list.matched) return {...list,ready:false};
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const scope=Array.from(document.querySelectorAll('[data-pagelet="BillingHubPaymentMethodsBillableAccountCard"]')).filter(visible)[0];
    const labels=root=>Array.from(root.querySelectorAll('[role="listitem"]')).filter(visible)
        .map(item=>({item,tail:clean(item.innerText).match(/(?:[·•*…]\s*){2,}([0-9]{4})$/)?.[1]})).filter(x=>x.tail);
    const matches=labels(scope).filter(x=>x.tail===args.last4);
    if(matches.length!==1) return {ready:false,reason:'ambiguous_card'};
    let root=matches[0].item;
    while(root && root!==scope) {
        const cardLabels=labels(root);
        if(cardLabels.length>1) break;
        const buttons=Array.from(root.querySelectorAll('button,[role="button"]'))
            .filter(e=>visible(e) && e.getAttribute('aria-haspopup')==='menu');
        if(buttons.length>1) return {ready:false,reason:'ambiguous_menu_button'};
        if(buttons.length===1) {
            const menuId=buttons[0].getAttribute('aria-controls');
            if(!menuId) return {ready:false,reason:'missing_menu_reference'};
            buttons[0].setAttribute('data-billing-check-more',args.marker);
            return {ready:true,menu_id:menuId};
        }
        root=root.parentElement;
    }
    return {ready:false,reason:'missing_menu_button'};
}"""


CARD_OPEN_MENU_SCAN = r"""({menuId,marker}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const roots=Array.from(document.querySelectorAll('[id]')).filter(e=>e.id===menuId && visible(e));
    if(roots.length>1) return {ready:false,reason:'ambiguous_menu'};
    if(!roots.length) return {ready:false,reason:'missing_menu'};
    const items=Array.from(roots[0].querySelectorAll('[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]')).filter(visible);
    if(!items.length) return {ready:false,reason:'loading_menu'};
    roots[0].setAttribute('data-billing-check-menu',marker);
    return {ready:true};
}"""


def open_target_card_menu(page, parameters, timeout=120, action_timeout=30, before_menu_click=None):
    """尾号唯一且按钮关联明确后点一次；只等待所属菜单，不选任何菜单项。"""
    args = dict(account=parameters['asset_id'], last4=parameters['last4'], marker=uuid.uuid4().hex)
    clicked = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            state = page.evaluate(CARD_MORE_SCAN, args)
            if state.get('reason') in ('ambiguous_account', 'wrong_tab', 'wrong_account', 'dialog',
                                      'page_error', 'ambiguous_card', 'ambiguous_menu_button', 'missing_menu_reference'):
                raise CardMenuReview('目标尾号卡位或三个点按钮无法唯一确认，停止待核查')
            if state.get('ready'):
                button = page.locator(f'[data-billing-check-more="{args["marker"]}"]').and_(page.locator(':visible'))
                if button.count() == 1 and button.is_enabled() \
                        and button.get_attribute('aria-disabled') != 'true' \
                        and button.get_attribute('aria-busy') != 'true':
                    break
            if time.monotonic() >= deadline:
                raise CardMenuReview('未等到目标卡可操作的三个点按钮，停止待核查')
            time.sleep(0.1)
        if page.locator('[role="menu"],[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]').and_(page.locator(':visible')).count():
            raise CardMenuReview('已有支付方式菜单打开，停止本次点击待核查')
        current = page.evaluate(CARD_MORE_SCAN, args)
        if not current.get('ready') or current['menu_id'] != state['menu_id']:
            raise CardMenuReview('点击前目标卡或关联菜单发生变化，停止待核查')
        if before_menu_click is not None:
            before_menu_click()
        # 在任何有可能触发点击的调用之前记录尝试，不因超时重试。
        clicked = True
        button.click(timeout=action_timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            current = page.evaluate(CARD_MORE_SCAN, args)
            if current.get('reason') in ('ambiguous_account', 'wrong_tab', 'wrong_account', 'dialog',
                                       'page_error', 'ambiguous_card', 'ambiguous_menu_button', 'missing_menu_reference') \
                    or (current.get('ready') and current['menu_id'] != state['menu_id']):
                raise CardMenuReview('三个点已尝试点击，账户或卡位关联变化，停止且不重复点击', True)
            menu = page.evaluate(CARD_OPEN_MENU_SCAN, dict(menuId=state['menu_id'], marker=args['marker']))
            if menu.get('reason') == 'ambiguous_menu':
                raise CardMenuReview('三个点已尝试点击，关联菜单不唯一，停止且不重复点击', True)
            if current.get('ready') and menu.get('ready'):
                return dict(status='menu_opened', matched=True, matching_card_count=1,
                            menu_click_attempted=True, menu_clicked=True, menu_opened=True,
                            menu_id=state['menu_id'])
            if time.monotonic() >= deadline:
                raise CardMenuReview('三个点已尝试点击，但未确认关联菜单展开；停止且不重复点击，待核查', True)
            time.sleep(0.1)
    except PlaywrightError:
        raise CardMenuReview('目标卡菜单读取或点击结果不确定，停止待核查', clicked) from None
    except CardMenuReview:
        raise
    except CardCheckReview:
        raise CardMenuReview('目标卡菜单步骤的账户无法确认，停止待核查', clicked) from None


def check_tail_and_open_menu(page, parameters, timeout=120, before_menu_click=None):
    result = check_card_tail(page, parameters, timeout=timeout)
    if not result['matched']:
        return result
    if result['matching_card_count'] != 1:
        raise CardMenuReview('同尾号对应多个卡位，停止点击三个点待核查')
    return open_target_card_menu(page, parameters, timeout=timeout, before_menu_click=before_menu_click)


def click_target_default_menu(page, parameters, menu_result, timeout=120, action_timeout=30,
                              before_default_click=None):
    """只点击目标卡关联菜单项一次；核对弹窗目标尾号后停止，不点确认按钮。"""
    menu_id = menu_result.get('menu_id')
    if not isinstance(menu_id, str) or not menu_id:
        raise CardMenuReview('目标卡菜单缺少明确关联标识，停止待核查', True)
    args = dict(account=parameters['asset_id'], last4=parameters['last4'], marker=uuid.uuid4().hex)
    default_clicked = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            card = page.evaluate(CARD_MORE_SCAN, args)
            if card.get('reason') in ('ambiguous_account', 'wrong_tab', 'wrong_account', 'dialog', 'page_error',
                                     'ambiguous_card', 'ambiguous_menu_button', 'missing_menu_reference') \
                    or (card.get('ready') and card['menu_id'] != menu_id):
                raise CardMenuReview('点击菜单项前目标账户、卡位或菜单归属变化，停止待核查', True)
            menu = page.evaluate(DEFAULT_MENU_SCAN, dict(menuId=menu_id, marker=args['marker']))
            if menu.get('reason') in ('ambiguous_menu', 'ambiguous_action'):
                raise CardMenuReview('目标卡菜单里的 Set as default 不唯一，停止待核查', True)
            if card.get('ready') and menu.get('ready'):
                action = page.locator(f'[data-billing-default-action="{args["marker"]}"]').and_(page.locator(':visible'))
                if action.count() == 1 and action.is_enabled() \
                        and action.get_attribute('aria-disabled') != 'true' \
                        and action.get_attribute('aria-busy') != 'true':
                    break
            if time.monotonic() >= deadline:
                raise CardMenuReview('未等到关联菜单里可操作的 Set as default，停止且不重复打开菜单', True)
            time.sleep(0.1)
        # 复查卡位与菜单项，动态 ID 不参与固定定位。
        _check_url(page, parameters)
        card = page.evaluate(CARD_MORE_SCAN, args)
        menu = page.evaluate(DEFAULT_MENU_SCAN, dict(menuId=menu_id, marker=args['marker']))
        if not card.get('ready') or card['menu_id'] != menu_id or not menu.get('ready'):
            raise CardMenuReview('菜单点击前卡位或 Set as default 已变化，停止待核查', True)
        if before_default_click is not None:
            before_default_click()
        default_clicked = True
        action.click(timeout=action_timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            state = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
            if state.get('reason') in ('ambiguous_confirmation', 'unrecognized_confirmation',
                                     'wrong_confirmation_card', 'verification_inputs', 'confirmation_error'):
                raise CardMenuReview('Set as default 已尝试点击，后续确认弹窗无法确认，停止且不重复点击', True, True)
            if state.get('ready'):
                # 保留确认页；不调用默认卡确认、Done 或 Default 标记核查。
                return dict(status='default_confirmation_ready', matched=True, matching_card_count=1,
                            menu_click_attempted=True, menu_clicked=True, menu_opened=True,
                            default_click_attempted=True, default_menu_clicked=True,
                            confirmation_ready=True, default_confirmed=False)
            if time.monotonic() >= deadline:
                raise CardMenuReview('Set as default 已尝试点击，未等到目标尾号确认弹窗，停止且不重复点击', True, True)
            time.sleep(0.1)
    except PlaywrightError:
        raise CardMenuReview('目标卡 Set as default 菜单步骤结果不确定，停止待核查', True, default_clicked) from None
    except CardMenuReview:
        raise
    except CardCheckReview:
        raise CardMenuReview('目标卡 Set as default 步骤的账户无法确认，停止待核查', True, default_clicked) from None


def check_tail_menu_and_default(page, parameters, timeout=120, before_menu_click=None, before_default_click=None):
    result = check_tail_and_open_menu(page, parameters, timeout=timeout, before_menu_click=before_menu_click)
    if not result['matched']:
        return result
    return click_target_default_menu(page, parameters, result, timeout=timeout,
                                     before_default_click=before_default_click)


def confirm_target_default_once(page, parameters, prior_result, timeout=120, action_timeout=30,
                                before_confirmation_click=None):
    """提交唯一目标卡确认一次，等待目标成功提示；不点击 Done 或复核 Default。"""
    if prior_result.get('status') != 'default_confirmation_ready' or prior_result.get('confirmation_ready') is not True:
        raise CardMenuReview('尚未确认目标卡确认弹窗，停止待核查', True, True)
    args = dict(last4=parameters['last4'], marker=uuid.uuid4().hex)
    attempted = False
    invalid_confirmation = ('ambiguous_confirmation', 'unrecognized_confirmation',
                            'wrong_confirmation_card', 'verification_inputs', 'confirmation_error')
    invalid_success = ('ambiguous_success', 'wrong_success_card', 'unrecognized_success',
                       'verification_inputs', 'success_error')
    try:
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            state = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
            if state.get('reason') in invalid_confirmation:
                raise CardMenuReview('确认弹窗目标卡或校验结果不明确，停止待核查', True, True)
            if state.get('ready'):
                button = page.locator(f'[data-billing-default-confirm="{args["marker"]}"]').and_(page.locator(':visible'))
                if button.count() == 1 and button.is_enabled() \
                        and button.get_attribute('aria-disabled') != 'true' \
                        and button.get_attribute('aria-busy') != 'true':
                    # 启用后再次核对尾号，点击范围始终限定为该确认弹窗。
                    _check_url(page, parameters)
                    if page.evaluate(DEFAULT_CONFIRMATION_SCAN, args).get('ready'):
                        break
            if time.monotonic() >= deadline:
                raise CardMenuReview('未等到目标卡可操作的确认按钮，停止待核查', True, True)
            time.sleep(0.1)
        if before_confirmation_click is not None:
            before_confirmation_click()
        attempted = True
        button.click(timeout=action_timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            success = page.evaluate(DEFAULT_SUCCESS_SCAN, args)
            confirmation = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
            if success.get('reason') in invalid_success or confirmation.get('reason') in invalid_confirmation:
                raise CardMenuReview('默认卡确认已尝试提交，后续页面无法确认，停止且不重复提交', True, True, True)
            if success.get('ready') and not confirmation.get('ready') \
                    and confirmation.get('reason') == 'missing_confirmation':
                return dict(prior_result, status='default_success_ready',
                            confirmation_click_attempted=True, confirmation_clicked=True,
                            default_success_ready=True, done_clicked=False, default_confirmed=False)
            if time.monotonic() >= deadline:
                raise CardMenuReview('默认卡确认已尝试提交，两分钟内未确认目标成功提示，停止且不重复提交', True, True, True)
            time.sleep(0.1)
    except CardMenuReview:
        raise
    except Exception:
        # 不传播页面内容、控制地址或浏览器异常原文。
        raise CardMenuReview('默认卡确认步骤结果不确定，停止待核查', True, True, attempted) from None


def check_tail_and_submit_default(page, parameters, timeout=120, before_menu_click=None,
                                  before_default_click=None, before_confirmation_click=None):
    result = check_tail_menu_and_default(page, parameters, timeout=timeout,
                                         before_menu_click=before_menu_click, before_default_click=before_default_click)
    if not result['matched']:
        return result
    return confirm_target_default_once(page, parameters, result, timeout=timeout,
                                       before_confirmation_click=before_confirmation_click)


def close_target_default_success_once(page, parameters, prior_result, timeout=120, action_timeout=30,
                                      before_done_click=None):
    """核对目标成功提示，只点其 Done 一次并等待关闭；不核查卡片 Default。"""
    if prior_result.get('status') != 'default_success_ready' or prior_result.get('default_success_ready') is not True:
        raise CardMenuReview('目标卡成功提示尚未确认，停止待核查', True, True, True)
    args = dict(last4=parameters['last4'], marker=uuid.uuid4().hex)
    attempted = False
    original = None
    invalid_success = ('ambiguous_success', 'wrong_success_card', 'unrecognized_success',
                       'verification_inputs', 'success_error')
    try:
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            state = page.evaluate(DEFAULT_SUCCESS_SCAN, args)
            if state.get('reason') in invalid_success:
                raise CardMenuReview('成功提示的目标尾号或控件无法确认，停止待核查', True, True, True)
            if state.get('ready'):
                button = page.locator(f'[data-billing-default-done="{args["marker"]}"]').and_(page.locator(':visible'))
                if button.count() == 1 and button.is_enabled() \
                        and button.get_attribute('aria-disabled') != 'true' \
                        and button.get_attribute('aria-busy') != 'true':
                    _check_url(page, parameters)
                    if page.evaluate(DEFAULT_SUCCESS_SCAN, args).get('ready'):
                        break
            if time.monotonic() >= deadline:
                raise CardMenuReview('未等到目标成功提示可操作的 Done，停止待核查', True, True, True)
            time.sleep(0.1)
        original = page.locator(f'[data-billing-default-success="{args["marker"]}"]').element_handle()
        if original is None:
            raise CardMenuReview('目标成功弹窗已变化，停止待核查', True, True, True)
        if before_done_click is not None:
            before_done_click()
        attempted = True
        button.click(timeout=action_timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            success = page.evaluate(DEFAULT_SUCCESS_SCAN, args)
            confirmation = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
            if success.get('reason') in invalid_success or confirmation.get('ready') \
                    or confirmation.get('reason') != 'missing_confirmation':
                raise CardMenuReview('Done 已尝试点击，后续弹窗无法确认，停止且不重复点击', True, True, True, True)
            closed = page.evaluate(r'''original => {
                const visible=e=>{
                    if(!e || !e.isConnected || e.closest('[hidden],[aria-hidden="true"]')) return false;
                    const s=getComputedStyle(e);
                    if(s.display==='none' || s.visibility==='hidden') return false;
                    // 用户提供的向导根节点采用 display:contents，需要看其子节点。
                    if(s.display==='contents') return Array.from(e.children).some(visible);
                    const r=e.getBoundingClientRect();return r.width>0 && r.height>0;
                };
                return !visible(original) && !Array.from(document.querySelectorAll('[role="dialog"],dialog')).some(visible);
            }''', original)
            if closed and success.get('reason') == 'missing_success':
                return dict(prior_result, status='default_done_closed', done_click_attempted=True,
                            done_clicked=True, success_closed=True, default_confirmed=False)
            if time.monotonic() >= deadline:
                raise CardMenuReview('Done 已尝试点击，两分钟内未确认弹窗关闭，停止且不重复点击', True, True, True, True)
            time.sleep(0.1)
    except CardMenuReview:
        raise
    except Exception:
        raise CardMenuReview('目标成功提示 Done 步骤结果不确定，停止待核查', True, True, True, attempted) from None
    finally:
        if original is not None:
            try:
                original.dispose()
            except PlaywrightError:
                pass


def check_tail_and_close_success(page, parameters, timeout=120, before_menu_click=None,
                                 before_default_click=None, before_confirmation_click=None, before_done_click=None):
    result = check_tail_and_submit_default(page, parameters, timeout=timeout, before_menu_click=before_menu_click,
                                          before_default_click=before_default_click,
                                          before_confirmation_click=before_confirmation_click)
    if not result['matched']:
        return result
    return close_target_default_success_once(page, parameters, result, timeout=timeout, before_done_click=before_done_click)


CARD_TAIL_DEFAULT_SCAN = r"""args => {
    // 在同一次 DOM 读取中核对完整列表、当前账户和标记所属卡位。
    const list=(""" + CARD_TAIL_SCAN + r""")(args);
    if(!list.ready || !list.matched) return {...list,ready:false};
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const scope=Array.from(document.querySelectorAll('[data-pagelet="BillingHubPaymentMethodsBillableAccountCard"]')).filter(visible)[0];
    const labels=root=>Array.from(root.querySelectorAll('[role="listitem"]')).filter(visible);
    const matches=labels(scope).filter(e=>clean(e.innerText).match(/(?:[·•*…]\s*){2,}([0-9]{4})$/)?.[1]===args.last4);
    if(matches.length!==1) return {ready:false,reason:'ambiguous_card'};
    const badges=Array.from(scope.querySelectorAll('span,div')).filter(e=>visible(e) && clean(e.innerText)==='Default');
    const defaults=badges.filter(e=>!badges.some(child=>child!==e && e.contains(child)));
    let root=matches[0].parentElement, fallback=null, card=null;
    while(root && root!==scope) {
        if(labels(root).length!==1) break;
        // 优先用卡位自己的菜单按钮确定范围；按钮不可见时兼容同卡位默认标记。
        if(!fallback && defaults.some(e=>root.contains(e))) fallback=root;
        if(Array.from(root.querySelectorAll('button,[role="button"]')).some(e=>visible(e) && e.getAttribute('aria-haspopup')==='menu')) {
            card=root;break;
        }
        root=root.parentElement;
    }
    card=card||fallback;
    if(!card) return {ready:false,reason:'missing_card_boundary'};
    const targetDefaults=defaults.filter(e=>card.contains(e));
    if(targetDefaults.length>1) return {ready:false,reason:'ambiguous_default'};
    return {ready:true,matching_card_count:1,target_is_default:targetDefaults.length===1,
        default_count:defaults.length,other_default_count:defaults.length-targetDefaults.length};
}"""


def verify_target_default(page, parameters, prior_result, timeout=120):
    """仅在 Done 关闭后读取目标及其他卡的 Default 标记，不重试任何操作。"""
    if prior_result.get('status') != 'default_done_closed' or prior_result.get('success_closed') is not True:
        raise CardMenuReview('尚未确认 Done 关闭，不能核查最终默认卡', True, True, True, True)
    args = dict(account=parameters['asset_id'], last4=parameters['last4'], marker=uuid.uuid4().hex)
    try:
        deadline = time.monotonic() + timeout
        while True:
            _check_url(page, parameters)
            # 兼容未带 role=dialog 的向导，不能把残留提示当作卡片列表核查。
            if page.evaluate(DEFAULT_SUCCESS_SCAN, args).get('reason') != 'missing_success' \
                    or page.evaluate(DEFAULT_CONFIRMATION_SCAN, args).get('reason') != 'missing_confirmation':
                raise CardDefaultReview('最终核查时仍有默认卡向导，停止待核查')
            state = page.evaluate(CARD_TAIL_DEFAULT_SCAN, args)
            if state.get('reason') in ('ambiguous_account', 'wrong_tab', 'wrong_account', 'dialog',
                                     'page_error', 'ambiguous_card', 'ambiguous_default'):
                raise CardDefaultReview('最终核查的账户、目标卡或 Default 标记无法确认，停止待核查')
            if state.get('ready') and state.get('target_is_default') is True \
                    and state.get('default_count') == 1 and state.get('other_default_count') == 0:
                return dict(prior_result, status='default_verified', default_confirmed=True,
                            matching_card_count=1, target_is_default=True, default_count=1, other_default_count=0)
            if time.monotonic() >= deadline:
                raise CardDefaultReview('两分钟内未确认目标 Default 及其他卡默认标记消失，停止待核查')
            time.sleep(0.1)
    except CardDefaultReview:
        raise
    except Exception:
        raise CardDefaultReview('最终默认卡核查失败，停止且不重新设置，待核查') from None


def check_tail_and_verify_default(page, parameters, timeout=120, before_menu_click=None,
                                  before_default_click=None, before_confirmation_click=None, before_done_click=None):
    result = check_tail_and_close_success(page, parameters, timeout=timeout, before_menu_click=before_menu_click,
                                          before_default_click=before_default_click,
                                          before_confirmation_click=before_confirmation_click, before_done_click=before_done_click)
    if not result['matched']:
        return result
    return verify_target_default(page, parameters, result, timeout=timeout)


def check_in_environment(environment_id, parameters, guard, before_menu_click=None, before_default_click=None,
                         before_confirmation_click=None, before_done_click=None):
    """独立页设置并核查目标默认卡；保留窗口，不重启环境。"""
    from shared.adspower import adspower_get
    from playwright.sync_api import sync_playwright
    guard(environment_id)
    try:
        data = adspower_get('/api/v1/browser/start', {'user_id': environment_id, 'ip_tab': 0})
        endpoint = data.get('ws', {}).get('puppeteer')
        if not isinstance(endpoint, str) or not endpoint:
            raise CardCheckReview('环境未提供浏览器连接地址')
        with sync_playwright() as driver:
            browser = driver.chromium.connect_over_cdp(endpoint, timeout=30000)
            if not browser.contexts:
                raise CardCheckReview('环境没有可用的登录上下文')
            guard(environment_id)
            page = browser.contexts[0].new_page()
            response = page.goto(payment_url(parameters), wait_until='domcontentloaded', timeout=45000)
            if response is not None and response.status >= 400:
                raise CardCheckReview('支付方式页面加载失败')
            return check_tail_and_verify_default(page, parameters, before_menu_click=before_menu_click,
                                                  before_default_click=before_default_click,
                                                  before_confirmation_click=before_confirmation_click,
                                                  before_done_click=before_done_click)
    except CardCheckReview:
        raise
    except Exception:
        # 不输出 AdsPower 响应、控制地址、浏览器错误或输入值。
        raise CardCheckReview('环境连接或页面读取失败，核对待核查') from None
