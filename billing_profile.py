"""读取当前已选中 Facebook 资料的显示名称，不选择或切换任何资料。"""

import time
import uuid

from playwright.sync_api import Error as PlaywrightError
from billing_location import BillingLocationReview


class BillingProfileReview(BillingLocationReview):
    """头像、当前资料或面板关闭结果不明确，停止绑卡。"""


PROFILE_SCAN = r"""({marker}) => {
    const visible=e=>{
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=text=>(text || '').replace(/\s+/g,' ').trim();
    const exact=(root,text)=>Array.from(root.querySelectorAll('div,span,h1,h2,h3,h4,button'))
        .some(e=>visible(e) && clean(e.innerText)===text);
    const titles=Array.from(document.querySelectorAll('div,span,h1,h2,h3,h4')).filter(e=>
        visible(e) && clean(e.innerText)==='Your profiles'
        && !Array.from(e.children).some(child=>clean(child.innerText)==='Your profiles'));
    if(titles.length!==1) return {ready:false,reason:titles.length?'ambiguous_panel':'missing_panel'};
    const title=titles[0];
    let panel=title.parentElement;
    while(panel && !['BODY','HTML'].includes(panel.tagName)) {
        if(exact(panel,'Log out') && Array.from(panel.querySelectorAll('input[type="radio"],[role="radio"]')).some(visible)) break;
        panel=panel.parentElement;
    }
    if(!panel || ['BODY','HTML'].includes(panel.tagName)) return {ready:false,reason:'missing_panel_scope'};
    const radios=Array.from(panel.querySelectorAll('input[type="radio"],[role="radio"]')).filter(visible);
    const selected=[];
    for(const radio of radios) {
        const aria=radio.getAttribute('aria-checked'), native=radio.tagName==='INPUT';
        if((aria!==null && !['true','false'].includes(aria)) || (!native && aria===null)
            || (native && aria!==null && radio.checked!==(aria==='true')))
            return {ready:false,reason:'inconsistent_radio_state'};
        if(native?radio.checked:aria==='true') selected.push(radio);
    }
    if(selected.length!==1) return {ready:false,reason:selected.length?'ambiguous_selected_profile':'unselected_profile'};
    const radio=selected[0], ids=(radio.getAttribute('aria-labelledby') || '').trim().split(/\s+/).filter(Boolean);
    const refs=Array.from(panel.querySelectorAll('[id]')).filter(e=>ids.includes(e.id));
    if(!ids.length || refs.length!==ids.length) return {ready:false,reason:'missing_reference'};
    const names=[];
    for(const ref of refs) {
        const candidates=[ref,...ref.querySelectorAll('[role="heading"]')].filter(e=>
            e.getAttribute('role')==='heading' && visible(e));
        for(const e of candidates) if(!names.includes(e)) names.push(e);
    }
    if(names.length!==1) return {ready:false,reason:'ambiguous_name'};
    const name=clean(names[0].innerText);
    if(!name || name.length>250) return {ready:false,reason:'empty_name'};
    const buttons=Array.from(panel.querySelectorAll('button,[role="button"]')).filter(visible);
    let closes=buttons.filter(e=>/^close(?:\s|$)/i.test(clean(e.getAttribute('aria-label') || e.innerText))
        || Array.from(e.querySelectorAll('title')).some(t=>/^close$/i.test(clean(t.textContent))));
    // 无可访问名称时，限定到标题所在最近的头部，仅接受唯一的空文字图标按钮。
    if(!closes.length) {
        let header=title.parentElement;
        while(header && panel.contains(header)) {
            const candidates=Array.from(header.querySelectorAll('button,[role="button"]')).filter(e=>
                visible(e) && !clean(e.innerText) && e.querySelector('svg,img') && !e.querySelector('input,[role="radio"]'));
            if(candidates.length) {closes=candidates;break;}
            if(header===panel) break;
            header=header.parentElement;
        }
    }
    if(closes.length!==1) return {ready:false,reason:closes.length?'ambiguous_close':'missing_close'};
    panel.setAttribute('data-billing-profile-panel',marker);
    closes[0].setAttribute('data-billing-profile-close',marker);
    return {ready:true,marker,name};
}"""


AVATAR_SCAN = r"""({marker}) => {
    const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';};
    let buttons=Array.from(document.querySelectorAll('button,[role="button"]')).filter(e=>
        visible(e) && e.querySelector('svg image') && e.querySelector('img[alt="Facebook"]')
        && !e.closest('[role="dialog"],[role="menu"]'));
    buttons=buttons.filter(e=>!buttons.some(child=>child!==e && e.contains(child)));
    if(buttons.length!==1) return {ready:false,reason:buttons.length?'ambiguous_avatar':'missing_avatar'};
    buttons[0].setAttribute('data-billing-profile-avatar',marker);
    return {ready:true,marker};
}"""


def read_selected_profile_name(page, timeout=15):
    """打开头像面板，读取唯一已选中资料的名称并关闭面板；不输出名称。"""
    deadline = time.monotonic() + timeout
    try:
        marker = uuid.uuid4().hex
        state = page.evaluate(PROFILE_SCAN, {"marker": marker})
        if state.get("reason") == "missing_panel":
            while True:
                avatar = page.evaluate(AVATAR_SCAN, {"marker": marker})
                if avatar.get("ready"):
                    break
                if avatar.get("reason") == "ambiguous_avatar" or time.monotonic() >= deadline:
                    raise BillingProfileReview("无法唯一识别 Facebook 头像入口")
                time.sleep(0.1)
            button = page.locator(f'[data-billing-profile-avatar="{marker}"]')
            if not button.is_enabled() or button.get_attribute("aria-disabled") == "true":
                raise BillingProfileReview("Facebook 头像入口不可点击")
            button.click(timeout=timeout * 1000)
            deadline = time.monotonic() + timeout
        while True:
            state = page.evaluate(PROFILE_SCAN, {"marker": marker})
            if state.get("ready"):
                break
            if not state.get("reason", "").startswith("missing_") or time.monotonic() >= deadline:
                raise BillingProfileReview("无法确定唯一的当前选中资料及姓名")
            time.sleep(0.1)
        close = page.locator(f'[data-billing-profile-close="{marker}"]')
        if not close.is_enabled() or close.get_attribute("aria-disabled") == "true":
            raise BillingProfileReview("资料面板关闭按钮不可点击")
        close.click(timeout=timeout * 1000)
        page.wait_for_function(r"""marker=>{
            const e=document.querySelector('[data-billing-profile-panel="'+marker+'"]');
            if(!e) return true;
            const r=e.getBoundingClientRect(),s=getComputedStyle(e);
            return !!e.closest('[hidden],[aria-hidden="true"]') || r.width===0 || r.height===0
                || s.display==='none' || s.visibility==='hidden';
        }""", arg=marker, timeout=timeout * 1000)
        return state["name"]
    except PlaywrightError:
        raise BillingProfileReview("资料读取或面板关闭结果不确定，停止且不重复点击") from None
