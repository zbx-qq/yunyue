"""定位目标卡，提交默认卡确认、关闭成功提示并复核默认标记；不输出卡片数据。"""

import time
import uuid
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError
from billing_card_details import card_details_targets
from billing_location import BillingLocationReview
from billing_test_log import emit as print


class BillingCardDefaultReview(BillingLocationReview):
    """目标卡片、菜单或默认状态无法确认，停止操作。"""


CARD_DEFAULT_SCAN = r"""({account,last4,month,year,marker}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const name=e=>e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'')
        .split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ') || e.innerText;
    const scopes=Array.from(document.querySelectorAll('[data-pagelet="BillingHubPaymentMethodsBillableAccountCard"]')).filter(visible);
    if(scopes.length!==1) return {ready:false,reason:scopes.length?'ambiguous_account':'missing_account'};
    const scope=scopes[0];
    const tabs=Array.from(scope.querySelectorAll('[role="tab"]')).filter(e=>visible(e) && clean(name(e))==='Ad accounts');
    if(tabs.length!==1) return {ready:false,reason:tabs.length?'ambiguous_account':'missing_account'};
    if(tabs[0].getAttribute('aria-selected')!=='true') return {ready:false,reason:'wrong_asset_tab'};
    const choices=Array.from(scope.querySelectorAll('[role="combobox"]')).filter(visible);
    if(choices.length!==1) return {ready:false,reason:choices.length?'ambiguous_account':'missing_account'};
    const selected=clean(name(choices[0])).match(/\(([0-9]+)\)$/);
    if(!selected) return {ready:false,reason:'missing_account'};
    if(selected[1]!==account) return {ready:false,reason:'wrong_selected_account'};
    const labels=root=>Array.from(root.querySelectorAll('[role="listitem"]')).filter(visible)
        .map(item=>({item,tail:clean(item.innerText).match(/(?:[·•*…]\s*){2,}([0-9]{4})$/)?.[1]}))
        .filter(x=>x.tail);
    const hasDefault=root=>Array.from(root.querySelectorAll('span,div')).some(e=>visible(e) && clean(e.innerText)==='Default');
    const cards=[];
    for(const label of labels(scope)) {
        let root=label.item.parentElement;
        while(root && root!==scope) {
            if(labels(root).length!==1) break;
            const expiry=Array.from(root.querySelectorAll('span,div')).filter(visible)
                .map(e=>clean(e.innerText).match(/^Expires\s+([0-9]{1,2})\/([0-9]{2}|[0-9]{4})$/))
                .filter(Boolean).map(x=>({month:Number(x[1]),year:Number(x[2])}));
            const dates=Array.from(new Map(expiry.map(x=>[x.month+'/'+x.year,x])).values());
            const buttons=Array.from(root.querySelectorAll('button,[role="button"]'))
                .filter(e=>visible(e) && e.getAttribute('aria-haspopup')==='menu');
            if(dates.length && (buttons.length || hasDefault(root))) {
                if(dates.length!==1) return {ready:false,reason:'ambiguous_card'};
                cards.push({root,tail:label.tail,date:dates[0],buttons,isDefault:hasDefault(root)});
                break;
            }
            root=root.parentElement;
        }
    }
    const matches=cards.filter(x=>x.tail===last4 && x.date.month===month
        && (x.date.year===year || x.date.year===2000+year));
    if(matches.length!==1) return {ready:false,reason:matches.length?'ambiguous_card':'missing_card'};
    const card=matches[0];
    if(card.buttons.length>1) return {ready:false,reason:'ambiguous_menu_button'};
    card.root.setAttribute('data-billing-default-card',marker);
    const button=card.buttons[0];
    if(button) button.setAttribute('data-billing-default-more',marker);
    // 按实际可见标记计数，连同未识别完整卡位中的标记也核查，避免漏掉旧卡。
    const badges=Array.from(scope.querySelectorAll('span,div')).filter(e=>visible(e) && clean(e.innerText)==='Default');
    const defaults=badges.filter(e=>!badges.some(child=>child!==e && e.contains(child)));
    return {ready:true,is_default:card.isDefault,default_count:defaults.length,
        other_default_count:defaults.filter(e=>!card.root.contains(e)).length,
        menu_id:button?.getAttribute('aria-controls')||'',has_button:!!button};
}"""


DEFAULT_MENU_SCAN = r"""({menuId,marker}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const roots=Array.from(document.querySelectorAll('[id]')).filter(e=>e.id===menuId && visible(e));
    if(roots.length!==1) return {ready:false,reason:roots.length?'ambiguous_menu':'missing_menu'};
    const name=e=>e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'')
        .split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ') || e.innerText;
    const items=Array.from(roots[0].querySelectorAll('[role="menuitem"]')).filter(e=>
        visible(e) && (name(e)||'').replace(/\s+/g,' ').trim()==='Set as default');
    if(items.length!==1) return {ready:false,reason:items.length?'ambiguous_action':'missing_action'};
    items[0].setAttribute('data-billing-default-action',marker);
    return {ready:true};
}"""


DEFAULT_CONFIRMATION_SCAN = r"""({last4,marker}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const name=e=>e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'')
        .split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ') || e.innerText;
    const leaves=nodes=>nodes.filter(e=>!nodes.some(child=>child!==e && e.contains(child)));
    const titles=leaves(Array.from(document.querySelectorAll('h1,h2,h3,span,div'))
        .filter(e=>visible(e) && clean(e.innerText)==='Update payment method'));
    if(titles.length!==1) return {ready:false,reason:titles.length?'ambiguous_confirmation':'missing_confirmation'};
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
    const roots=dialogs.filter(e=>!dialogs.some(child=>child!==e && e.contains(child)));
    if(roots.length>1) return {ready:false,reason:'ambiguous_confirmation'};
    let root=roots.length===1 ? roots[0] : titles[0].parentElement;
    if(roots.length===1 && !root.contains(titles[0])) return {ready:false,reason:'unrecognized_confirmation'};
    const cardLabels=r=>leaves(Array.from(r.querySelectorAll('span,div,p'))
        .filter(e=>visible(e) && /^Set\s+.+?(?:[·•*…]\s*){2,}[0-9]{4}\s+as your default$/i.test(clean(e.innerText))));
    const actions=r=>Array.from(r.querySelectorAll('button,[role="button"]'))
        .filter(e=>visible(e) && clean(name(e))==='Set as default');
    if(roots.length===0) {
        // 兼容用户提供的内层 DOM 未带 role=dialog；限定标题、卡片提示、Close 和按钮的共同容器。
        while(root && root!==document.body && root!==document.documentElement) {
            if(root.matches('[data-pagelet="BillingHubPaymentMethodsBillableAccountCard"]'))
                return {ready:false,reason:'unrecognized_confirmation'};
            const close=Array.from(root.querySelectorAll('button,[role="button"]'))
                .filter(e=>visible(e) && clean(name(e))==='Close');
            if(cardLabels(root).length && actions(root).length && close.length===1) break;
            root=root.parentElement;
        }
        if(!root || root===document.body || root===document.documentElement)
            return {ready:false,reason:'missing_confirmation'};
    }
    const labels=cardLabels(root),buttons=actions(root);
    if(labels.length>1 || buttons.length>1) return {ready:false,reason:'ambiguous_confirmation'};
    if(labels.length===0) return {ready:false,reason:'missing_confirmation_card'};
    const tail=clean(labels[0].innerText).match(/(?:[·•*…]\s*){2,}([0-9]{4})\s+as your default$/i)?.[1];
    if(tail!==last4) return {ready:false,reason:'wrong_confirmation_card'};
    if(Array.from(root.querySelectorAll('input,textarea,select,[contenteditable="true"]')).some(visible))
        return {ready:false,reason:'verification_inputs'};
    if(Array.from(root.querySelectorAll('[aria-invalid="true"],[role="alert"]')).some(e=>visible(e) &&
        (e.getAttribute('aria-invalid')==='true' || clean(e.innerText))))
        return {ready:false,reason:'confirmation_error'};
    if(buttons.length!==1) return {ready:false,reason:'missing_confirmation_button'};
    root.setAttribute('data-billing-default-confirmation',marker);
    buttons[0].setAttribute('data-billing-default-confirm',marker);
    return {ready:true};
}"""


DEFAULT_SUCCESS_SCAN = r"""({last4,marker}) => {
    const visible=e=>{
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=t=>(t||'').replace(/\s+/g,' ').trim();
    const name=e=>e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'')
        .split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ') || e.innerText;
    const nodes=Array.from(document.querySelectorAll('h1,h2,h3,span,div,p'))
        .filter(e=>visible(e) && /^.+?(?:[·•*…]\s*){2,}[0-9]{4}\s+is now your default$/i.test(clean(e.innerText)));
    const titles=nodes.filter(e=>!nodes.some(child=>child!==e && e.contains(child)));
    if(titles.length!==1) return {ready:false,reason:titles.length?'ambiguous_success':'missing_success'};
    const tail=clean(titles[0].innerText).match(/(?:[·•*…]\s*){2,}([0-9]{4})\s+is now your default$/i)?.[1];
    if(tail!==last4) return {ready:false,reason:'wrong_success_card'};
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
    const inner=dialogs.filter(e=>!dialogs.some(child=>child!==e && e.contains(child)));
    if(inner.length>1) return {ready:false,reason:'ambiguous_success'};
    const surfaces=Array.from(document.querySelectorAll('[data-surface="/bizweb:billing_hub/wizard:make_primary"]'))
        .filter(e=>e.contains(titles[0]) && !e.closest('[hidden],[aria-hidden="true"]'));
    const wrappers=surfaces.filter(e=>!surfaces.some(child=>child!==e && e.contains(child)));
    if(wrappers.length>1) return {ready:false,reason:'ambiguous_success'};
    const root=wrappers[0] || inner[0];
    if(!root || !root.contains(titles[0]) || (inner.length && !inner[0].contains(titles[0])))
        return {ready:false,reason:'unrecognized_success'};
    if(Array.from(root.querySelectorAll('input,textarea,select,[contenteditable="true"]')).some(visible))
        return {ready:false,reason:'verification_inputs'};
    if(Array.from(root.querySelectorAll('[aria-invalid="true"],[role="alert"]')).some(e=>visible(e) &&
        (e.getAttribute('aria-invalid')==='true' || clean(e.innerText))))
        return {ready:false,reason:'success_error'};
    const buttons=Array.from(root.querySelectorAll('button,[role="button"]'))
        .filter(e=>visible(e) && clean(name(e))==='Done');
    if(buttons.length!==1) return {ready:false,reason:buttons.length?'ambiguous_success':'missing_success_button'};
    root.setAttribute('data-billing-default-success',marker);
    buttons[0].setAttribute('data-billing-default-done',marker);
    return {ready:true};
}"""


def _verified_result(menu_clicked, default_clicked, confirmation_clicked=False, already_default=False):
    return {'matching_card_confirmed': True, 'menu_clicked': menu_clicked,
            'default_clicked': default_clicked, 'confirmation_clicked': confirmation_clicked,
            'confirmation_step': 'dialog_exited' if confirmation_clicked else 'skipped_already_default',
            'default_done_clicked': confirmation_clicked,
            'already_default': already_default, 'default_confirmed': True,
            'other_defaults_cleared': True, 'binding_status': 'success'}


def _success_state(page, parameters, args):
    _check_account_url(page, parameters)
    state = page.evaluate(DEFAULT_SUCCESS_SCAN, args)
    if state.get('reason') in ('ambiguous_success', 'wrong_success_card', 'unrecognized_success',
                             'verification_inputs', 'success_error'):
        raise BillingCardDefaultReview("默认卡成功提示的尾号、控件或校验结果无法确认，停止待核查")
    return state


def _finish_default_once(page, parameters, args, timeout, loading_timeout):
    """限定默认卡成功提示，Done 只点一次；关闭后核查目标卡和其他卡的标记。"""
    deadline = time.monotonic() + loading_timeout
    next_notice = time.monotonic() + 15
    original = None
    clicked = False
    try:
        while True:
            state = _success_state(page, parameters, args)
            if state.get('ready'):
                button = page.locator(f'[data-billing-default-done="{args["marker"]}"]').and_(page.locator(':visible'))
                if button.count() == 1 and _is_enabled(button) \
                        and _success_state(page, parameters, args).get('ready'):
                    break
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("未等到目标卡默认设置成功提示中可操作的 Done，停止待核查")
            if time.monotonic() >= next_notice:
                print("默认卡确认已提交，正在等待目标卡成功提示的 Done，不会重复提交。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        original = button.element_handle()
        clicked = True
        button.click(timeout=timeout * 1000)
        deadline = time.monotonic() + loading_timeout
        next_notice = time.monotonic() + 15
        while True:
            state = _success_state(page, parameters, args)
            exited = page.evaluate(r"""original => {
                if(!original || !original.isConnected) return true;
                const r=original.getBoundingClientRect(),s=getComputedStyle(original);
                return !!original.closest('[hidden],[aria-hidden="true"]') || !r.width || !r.height
                    || s.display==='none' || s.visibility==='hidden';
            }""", original)
            if exited and state.get('reason') == 'missing_success':
                break
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("默认卡成功提示 Done 已尝试点击，弹窗退出不确定；停止且不重复点击，待核查")
            if time.monotonic() >= next_notice:
                print("默认卡成功提示 Done 已点击一次，正在等待弹窗关闭，不会重复点击。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        deadline = time.monotonic() + loading_timeout
        next_notice = time.monotonic() + 15
        while True:
            _no_dialog(page)
            state = _scan_target(page, parameters, args)
            if state.get('ready') and state['is_default'] and state['default_count'] == 1 \
                    and state['other_default_count'] == 0:
                return
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("Done 已退出，但目标卡 Default 标记或旧卡默认标记消失尚未确认；停止待核查")
            if time.monotonic() >= next_notice:
                print("默认卡成功提示已关闭，正在复核目标卡 Default 及其他卡默认标记消失，不会重复设置。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
    except PlaywrightError:
        message = "默认卡成功提示 Done 已尝试点击，最终结果不确定；停止且不重复点击，待核查" if clicked \
            else "默认卡成功提示无法确认，停止待核查"
        raise BillingCardDefaultReview(message) from None
    finally:
        if original is not None:
            try:
                original.dispose()
            except PlaywrightError:
                pass


def _confirmation_state(page, parameters, args):
    _check_account_url(page, parameters)
    state = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
    if state.get('reason') in ('ambiguous_confirmation', 'unrecognized_confirmation',
                             'wrong_confirmation_card', 'verification_inputs', 'confirmation_error'):
        raise BillingCardDefaultReview("默认卡确认弹窗的目标尾号、控件或校验结果不明确，停止待核查")
    return state


def _confirm_default_once(page, parameters, args, timeout, loading_timeout):
    """只提交目标卡的 Update payment method 弹窗一次，不检查 Default 标记。"""
    deadline = time.monotonic() + loading_timeout
    next_notice = time.monotonic() + 15
    original = None
    clicked = False
    try:
        while True:
            state = _confirmation_state(page, parameters, args)
            if state.get('ready'):
                button = page.locator(f'[data-billing-default-confirm="{args["marker"]}"]').and_(page.locator(':visible'))
                if button.count() == 1 and _is_enabled(button):
                    # 按钮启用后再次核对弹窗尾号，避免等待期间内容发生变化。
                    if _confirmation_state(page, parameters, args).get('ready'):
                        break
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("菜单项已点击，未等到目标卡可操作的 Set as default 确认按钮，停止待核查")
            if time.monotonic() >= next_notice:
                print("菜单 Set as default 已点击一次，正在等待目标卡确认弹窗加载，不会重复点击。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        original = button.element_handle()
        clicked = True
        button.click(timeout=timeout * 1000)
        deadline = time.monotonic() + loading_timeout
        next_notice = time.monotonic() + 15
        while True:
            _check_account_url(page, parameters)
            exited = page.evaluate(r"""original => {
                const visible=e=>{
                    if(!e || !e.isConnected) return false;
                    const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                    return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
                        && s.display!=='none' && s.visibility!=='hidden';
                };
                const clean=t=>(t||'').replace(/\s+/g,' ').trim();
                const titleVisible=Array.from(document.querySelectorAll('h1,h2,h3,span,div'))
                    .some(e=>visible(e) && clean(e.innerText)==='Update payment method');
                return !titleVisible && !visible(original);
            }""", original)
            if exited:
                return
            # 向导可能原地更新为成功页，并复用按钮节点显示 Done。
            success = page.evaluate(DEFAULT_SUCCESS_SCAN, args)
            if success.get('ready'):
                return
            if success.get('reason') in ('ambiguous_success', 'wrong_success_card',
                                       'unrecognized_success', 'verification_inputs', 'success_error'):
                raise BillingCardDefaultReview("默认卡确认已提交，后续成功提示无法确认；停止且不重复点击，待核查")
            state = page.evaluate(DEFAULT_CONFIRMATION_SCAN, args)
            if state.get('reason') in ('ambiguous_confirmation', 'unrecognized_confirmation',
                                     'wrong_confirmation_card', 'verification_inputs', 'confirmation_error'):
                raise BillingCardDefaultReview("默认卡确认按钮已尝试点击，弹窗返回异常或验证要求；停止且不重复点击，待核查")
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("默认卡确认按钮已尝试点击，弹窗退出结果不确定；停止且不重复点击，待核查")
            if time.monotonic() >= next_notice:
                print("确认弹窗 Set as default 已点击一次，正在等待弹窗退出，不会重复点击。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
    except PlaywrightError:
        message = "默认卡确认按钮已尝试点击，结果不确定；停止且不重复点击，待核查" if clicked \
            else "默认卡确认弹窗无法确认，停止待核查"
        raise BillingCardDefaultReview(message) from None
    finally:
        if original is not None:
            try:
                original.dispose()
            except PlaywrightError:
                pass


def _check_account_url(page, parameters):
    location = urlsplit(page.url)
    query = parse_qs(location.query)
    if location.scheme != 'https' or location.netloc != 'business.facebook.com' \
            or location.path.rstrip('/') != '/latest/billing_hub/payment_methods':
        raise BillingCardDefaultReview("默认卡操作不在本任务的支付方式页面，停止操作")
    for field in ('asset_id', 'business_id', 'payment_account_id'):
        if field == 'payment_account_id' and field not in parameters:
            continue
        value = parameters.get(field)
        text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ''
        if not 1 <= len(text) <= 32 or not text.isascii() or not text.isdecimal() \
                or int(text) <= 0 or query.get(field) != [text]:
            raise BillingCardDefaultReview("默认卡页面的账户参数与任务不一致，停止操作")


def _scan_target(page, parameters, scan_args):
    _check_account_url(page, parameters)
    state = page.evaluate(CARD_DEFAULT_SCAN, scan_args)
    if state.get('reason') in ('ambiguous_account', 'wrong_asset_tab', 'wrong_selected_account',
                             'ambiguous_card', 'ambiguous_menu_button'):
        raise BillingCardDefaultReview("当前账户或尾号及有效期匹配的卡片不唯一、不可确认，停止待核查")
    return state


def _no_dialog(page):
    if page.locator('[role="dialog"],dialog').and_(page.locator(':visible')).count():
        raise BillingCardDefaultReview("默认卡操作出现确认或验证弹窗，停止待核查")
    # 用户提供的确认弹窗内层可能没有 dialog 角色；也不能复用已有的确认窗口。
    if page.evaluate(r"""() => Array.from(document.querySelectorAll('h1,h2,h3,span,div')).some(e=>{
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden'
            && ((e.innerText||'').replace(/\s+/g,' ').trim()==='Update payment method'
                || /^.+?(?:[·•*…]\s*){2,}[0-9]{4}\s+is now your default$/i
                    .test((e.innerText||'').replace(/\s+/g,' ').trim()));
    })"""):
        raise BillingCardDefaultReview("已有默认卡确认窗口打开，停止本次操作待核查")


def _is_enabled(control):
    return control.is_enabled() and control.get_attribute('aria-disabled') != 'true' \
        and control.get_attribute('aria-busy') != 'true'


def set_card_as_default(page, parameters, timeout=30, loading_timeout=120):
    """唯一匹配目标卡，菜单、确认及成功 Done 各点一次，最后核查默认标记。"""
    targets = card_details_targets(parameters, require_name=False)
    month, year = map(int, targets['expiry'].split('/'))
    marker = uuid.uuid4().hex
    args = {'account': str(parameters.get('asset_id', '')).strip(),
            'last4': targets['card_number'][-4:], 'month': month, 'year': year, 'marker': marker}
    menu_clicked = default_clicked = False
    phase = 'locate'
    try:
        deadline = time.monotonic() + loading_timeout
        next_notice = time.monotonic() + 15
        while True:
            _no_dialog(page)
            state = _scan_target(page, parameters, args)
            if state.get('ready'):
                if state['is_default']:
                    if state['default_count'] != 1:
                        raise BillingCardDefaultReview("账户内默认卡标记不唯一，停止待核查")
                    return _verified_result(False, False, already_default=True)
                if not state['menu_id']:
                    raise BillingCardDefaultReview("目标卡缺少关联菜单标识，停止点击三个点")
                more = page.locator(f'[data-billing-default-more="{marker}"]').and_(page.locator(':visible'))
                if more.count() == 1 and _is_enabled(more):
                    break
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("未等到当前账户内唯一匹配尾号及有效期的可操作卡片，停止待核查")
            if time.monotonic() >= next_notice:
                print("正在等待当前账户卡片列表加载并核对目标卡，尚未设置默认卡。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        if page.locator('[role="menu"],[role="menuitem"]').and_(page.locator(':visible')).count():
            raise BillingCardDefaultReview("已有支付方式菜单打开，无法确认归属，停止操作")
        current = _scan_target(page, parameters, args)
        if current.get('ready') and current['is_default'] and current['default_count'] == 1:
            return _verified_result(False, False, already_default=True)
        if not current.get('ready') or current['menu_id'] != state['menu_id']:
            raise BillingCardDefaultReview("点击前目标卡或关联菜单已变化，停止操作")
        phase = 'menu'
        menu_id = state['menu_id']
        menu_clicked = True
        more.click(timeout=timeout * 1000)
        deadline = time.monotonic() + loading_timeout
        next_notice = time.monotonic() + 15
        while True:
            _no_dialog(page)
            current = _scan_target(page, parameters, args)
            if current.get('ready'):
                if current['is_default'] and current['default_count'] == 1:
                    return _verified_result(True, False, already_default=True)
                if current['is_default']:
                    raise BillingCardDefaultReview("账户内默认卡标记不唯一，停止待核查")
                if current['menu_id'] != menu_id:
                    raise BillingCardDefaultReview("目标卡的菜单关联发生变化，停止且不重复点击")
                state = page.evaluate(DEFAULT_MENU_SCAN, {'menuId': menu_id, 'marker': marker})
                if state.get('reason') in ('ambiguous_menu', 'ambiguous_action'):
                    raise BillingCardDefaultReview("目标卡菜单或 Set as default 不唯一，停止操作")
                if state.get('ready'):
                    action = page.locator(f'[data-billing-default-action="{marker}"]').and_(page.locator(':visible'))
                    if action.count() == 1 and _is_enabled(action):
                        break
            if time.monotonic() >= deadline:
                raise BillingCardDefaultReview("未等到目标卡关联菜单内可操作的 Set as default，不重复打开菜单，待核查")
            if time.monotonic() >= next_notice:
                print("目标卡三个点已点击一次，正在等待关联菜单加载，不会重复点击。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        current = _scan_target(page, parameters, args)
        if current.get('ready') and current['is_default'] and current['default_count'] == 1:
            return _verified_result(True, False, already_default=True)
        if not current.get('ready') or current['menu_id'] != menu_id or current['is_default']:
            raise BillingCardDefaultReview("设置默认卡前目标卡或关联菜单已变化，停止操作")
        _no_dialog(page)
        phase = 'default'
        default_clicked = True
        action.click(timeout=timeout * 1000)
        _confirm_default_once(page, parameters, args, timeout, loading_timeout)
        _finish_default_once(page, parameters, args, timeout, loading_timeout)
        return _verified_result(menu_clicked, default_clicked, confirmation_clicked=True)
    except PlaywrightError:
        # 不保留包含页面输入、卡号或控制地址的浏览器异常原文。
        if phase == 'default':
            raise BillingCardDefaultReview("设置默认卡已尝试执行，结果不确定；停止且不重复点击，待核查") from None
        if phase == 'menu':
            raise BillingCardDefaultReview("目标卡菜单点击或加载结果不确定，停止且不重复点击，待核查") from None
        raise BillingCardDefaultReview("目标卡片页面无法确认，停止待核查") from None
