"""根据任务目标填写企业地址四项，复核后可点击 Save；不读取其他输入值。"""

import time
import uuid

from billing_location import BillingLocationReview, normalized_location_text, _option_list


# 暂定内部字段名，正式推送格式确定后调整映射。
BUSINESS_FIELD_MAP = {"street_address_1": "street_address_1", "city": "city",
                      "state": "state", "zip_code": "zip_code"}
BUSINESS_FIELDS = tuple(BUSINESS_FIELD_MAP)


class BillingBusinessInfoReview(BillingLocationReview):
    """地址参数、控件或填写结果不明确，停止后续步骤。"""


def business_info_targets(parameters, field_map=None, state_aliases=None):
    if not isinstance(parameters, dict):
        raise BillingBusinessInfoReview("企业地址任务参数必须为对象")
    mapping = BUSINESS_FIELD_MAP if field_map is None else field_map
    targets = {}
    for field in BUSINESS_FIELDS:
        key = mapping.get(field)
        value = parameters.get(key) if isinstance(key, str) else None
        # 邮编也必须为字符串，不能从整数猜测已经丢失的前导零。
        if not isinstance(value, str) or not value.strip() or len(value) > 500:
            raise BillingBusinessInfoReview(f"缺少或无法识别目标 {field}，停止填写")
        if any(ord(char) < 32 for char in value):
            raise BillingBusinessInfoReview(f"{field} 必须为单行文本")
        targets[field] = value.strip()
    aliases = {normalized_location_text(key): value for key, value in (state_aliases or {}).items()}
    state = aliases.get(normalized_location_text(targets["state"]), targets["state"])
    if not isinstance(state, str) or not state.strip() or len(state) > 500:
        raise BillingBusinessInfoReview("州／省目标值映射无效")
    targets["state"] = state.strip()
    return targets


BUSINESS_SCAN = r"""({marker}) => {
    const visible = e => {
        const r=e.getBoundingClientRect(), s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean = text => (text || '').replace(/\s+/g,' ').trim();
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(e =>
        visible(e) && Array.from(e.querySelectorAll('h1,h2,h3,span,div')).some(child =>
            visible(child) && clean(child.innerText).toLowerCase()==='business info'));
    const roots = dialogs.filter(e => !dialogs.some(child => child!==e && e.contains(child)));
    if(roots.length!==1) return {ready:false,reason:roots.length?'ambiguous_dialog':'missing_dialog'};
    const root=roots[0], controls={}, fields={};
    for(const [field,label] of [['street_address_1','Street address 1'],['city','City or town'],['zip_code','ZIP code']]) {
        const labels=Array.from(root.querySelectorAll('label')).filter(e => visible(e) && clean(e.textContent)===label);
        if(labels.length!==1) return {ready:false,reason:(labels.length?'ambiguous_':'missing_')+field};
        const id=labels[0].getAttribute('for');
        const inputs=Array.from(root.querySelectorAll('input')).filter(e => id && e.id===id && visible(e));
        if(inputs.length!==1) return {ready:false,reason:(inputs.length?'ambiguous_':'missing_')+field};
        if(!['text','search','tel'].includes(inputs[0].type)) return {ready:false,reason:'ambiguous_input_type'};
        controls[field]=inputs[0]; fields[field]={value:inputs[0].value};
    }
    const states=Array.from(root.querySelectorAll('[role="combobox"]')).filter(e => visible(e) &&
        (e.getAttribute('aria-label')==='State' || Array.from(e.querySelectorAll('span,label')).some(child=>clean(child.textContent)==='State')));
    if(states.length!==1) return {ready:false,reason:states.length?'ambiguous_state':'missing_state'};
    controls.state=states[0];
    let stateText=clean(states[0].innerText);
    if(stateText.startsWith('State')) stateText=stateText.slice(5).trim();
    fields.state={value:stateText};
    for(const field of ['street_address_1','city','state','zip_code'])
        controls[field].setAttribute('data-billing-business-control',marker+'-'+field);
    root.setAttribute('data-billing-business-dialog',marker);
    return {ready:true,marker,fields};
}"""


def read_business_info(page, timeout=15):
    """使用 label 的动态 for 关联输入框，只读取四个目标控件。"""
    deadline = time.monotonic() + timeout
    while True:
        state = page.evaluate(BUSINESS_SCAN, {"marker": uuid.uuid4().hex})
        if state.get("ready"):
            return state
        if state.get("reason", "").startswith("ambiguous") or time.monotonic() >= deadline:
            raise BillingBusinessInfoReview("无法唯一识别企业地址四项控件")
        time.sleep(0.1)


def _control(page, state, field):
    return page.locator(f'[data-billing-business-control="{state["marker"]}-{field}"]')


def _verify_field(page, field, target, timeout):
    deadline = time.monotonic() + timeout
    while True:
        state = read_business_info(page, timeout)
        if normalized_location_text(state["fields"][field]["value"]) == normalized_location_text(target):
            return
        if time.monotonic() >= deadline:
            raise BillingBusinessInfoReview(f"{field} 填写后的结果未确认，停止操作")
        time.sleep(0.1)


def _select_state(page, state, target, timeout):
    trigger = _control(page, state, "state")
    trigger.click(timeout=timeout * 1000)
    box = _option_list(page, trigger, timeout)
    options = box.get_by_role("option").and_(page.locator(":visible"))
    options.first.wait_for(state="visible", timeout=timeout * 1000)
    matches = [index for index, text in enumerate(options.all_inner_texts())
               if normalized_location_text(text) == normalized_location_text(target)]
    if len(matches) != 1:
        raise BillingBusinessInfoReview("州／省目标选项缺失或不唯一，停止填写")
    option = options.nth(matches[0])
    if not option.is_enabled() or option.get_attribute("aria-disabled") == "true":
        raise BillingBusinessInfoReview("州／省目标选项不可用")
    option.click(timeout=timeout * 1000)
    _verify_field(page, "state", target, timeout)


def set_business_info(page, parameters, field_map=None, state_aliases=None, timeout=15):
    """填写不一致的项并复核；保留企业名称和地址第二行，永不点击 Save。"""
    targets = business_info_targets(parameters, field_map, state_aliases)
    initial = read_business_info(page, timeout)
    for field in BUSINESS_FIELDS:
        control = _control(page, initial, field)
        if normalized_location_text(initial["fields"][field]["value"]) != normalized_location_text(targets[field]):
            if not control.is_enabled() or control.get_attribute("aria-disabled") == "true" \
                    or (field != "state" and not control.is_editable()):
                raise BillingBusinessInfoReview(f"{field} 控件不可填写")
    changed = []
    # 先选州／省，之后重新识别输入框，处理选择时重新渲染或重置地址的情况。
    for field in ("state", "street_address_1", "city", "zip_code"):
        state = read_business_info(page, timeout)
        if normalized_location_text(state["fields"][field]["value"]) == normalized_location_text(targets[field]):
            continue
        if field == "state":
            _select_state(page, state, targets[field], timeout)
        else:
            control = _control(page, state, field)
            control.fill(targets[field], timeout=timeout * 1000)
            control.blur(timeout=timeout * 1000)
            _verify_field(page, field, targets[field], timeout)
        changed.append(field)
    final = read_business_info(page, timeout)
    current = {field: final["fields"][field]["value"] for field in BUSINESS_FIELDS}
    if any(normalized_location_text(current[field]) != normalized_location_text(targets[field])
           for field in BUSINESS_FIELDS):
        raise BillingBusinessInfoReview("填写后仍有企业地址信息不一致，停止后续操作")
    return {"matched": True, "changed": changed, "current": current, "expected": targets}


BUSINESS_SAVE_TRANSITION = r"""() => {
    const visible = e => {
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean = text => (text || '').replace(/\s+/g,' ').trim().toLowerCase();
    const hasText = (root,text) => Array.from(root.querySelectorAll('h1,h2,h3,span,div'))
        .some(e => visible(e) && clean(e.innerText)===text);
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
    if(dialogs.some(e=>hasText(e,'business info'))) return false;
    const overviews=dialogs.filter(e=>hasText(e,'add payment information') && hasText(e,'business and tax info'));
    const roots=overviews.filter(e=>!overviews.some(child=>child!==e && e.contains(child)));
    return roots.length===1;
}"""


def click_business_save(page, parameters, field_map=None, state_aliases=None, timeout=15):
    """四项复核一致后，仅点击当前企业信息弹窗的 Save 一次。"""
    targets = business_info_targets(parameters, field_map, state_aliases)
    deadline = time.monotonic() + timeout
    while True:
        state = read_business_info(page, timeout)
        if any(normalized_location_text(state["fields"][field]["value"])
               != normalized_location_text(targets[field]) for field in BUSINESS_FIELDS):
            raise BillingBusinessInfoReview("企业地址四项与任务目标不一致，停止点击 Save")
        dialog = page.locator(f'[data-billing-business-dialog="{state["marker"]}"]')
        button = dialog.get_by_role("button", name="Save", exact=True).and_(page.locator(":visible"))
        count = button.count()
        if count > 1:
            raise BillingBusinessInfoReview("当前企业信息弹窗的 Save 按钮不唯一")
        if count == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true":
            break
        if time.monotonic() >= deadline:
            raise BillingBusinessInfoReview("未等到唯一可见且启用的 Save 按钮")
        time.sleep(0.1)
    try:
        button.click(timeout=timeout * 1000)
        page.wait_for_function(BUSINESS_SAVE_TRANSITION, timeout=timeout * 1000)
    except Exception as exc:
        raise BillingBusinessInfoReview("Save 点击或返回总览的结果不确定，停止且不重复点击") from exc
    # 返回总览只确认本编辑步骤结束，不代表银行卡绑定成功。
    return "business_save_returned_to_overview"


def set_business_info_and_save(page, parameters, field_map=None, state_aliases=None, timeout=15):
    result = set_business_info(page, parameters, field_map, state_aliases, timeout)
    result["save_step"] = click_business_save(page, parameters, field_map, state_aliases, timeout)
    return result
