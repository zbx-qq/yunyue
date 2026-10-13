"""填写银行卡信息；可在复核后提交 Save 一次，不输出敏感字段值。"""

import re
import time
import uuid

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from billing.location import BillingLocationReview
from billing.test_log import emit as print


# 正式推送字段确定后调整映射；值只在当前进程内用于填写和复核。
CARD_FIELD_MAP = {"name_on_card": "name_on_card", "card_number": "card_number",
                  "expiry": "expiry", "cvv": "cvv"}
CARD_FIELDS = tuple(CARD_FIELD_MAP)
CARD_PUSH_FIELD_MAP = {field: key for field, key in CARD_FIELD_MAP.items() if field != "name_on_card"}


class BillingCardDetailsReview(BillingLocationReview):
    """银行卡参数、控件或校验结果不明确，停止操作。"""


def card_details_targets(parameters, field_map=None, require_name=True):
    if not isinstance(parameters, dict):
        raise BillingCardDetailsReview("银行卡任务参数必须为对象")
    mapping = CARD_FIELD_MAP if field_map is None else field_map
    result = {}
    for field in CARD_FIELDS:
        if field == "name_on_card" and not require_name:
            continue
        key = mapping.get(field)
        value = parameters.get(key) if isinstance(key, str) else None
        if not isinstance(value, str) or not value.strip() or len(value) > 250 \
                or any(ord(char) < 32 for char in value):
            raise BillingCardDetailsReview(f"缺少或无法识别目标 {field}，停止填写")
        result[field] = value.strip()
    if not re.fullmatch(r"[0-9 -]+", result["card_number"]):
        raise BillingCardDetailsReview("卡号格式无法识别，停止填写")
    result["card_number"] = re.sub(r"[ -]", "", result["card_number"])
    if not 12 <= len(result["card_number"]) <= 19:
        raise BillingCardDetailsReview("卡号位数无法识别，停止填写")
    if not re.fullmatch(r"(?:0[1-9]|1[0-2])/[0-9]{2}", result["expiry"]):
        raise BillingCardDetailsReview("有效期必须为 MM/YY 格式，停止填写")
    if not re.fullmatch(r"[0-9]{3,4}", result["cvv"]):
        raise BillingCardDetailsReview("CVV 必须为三或四位数字文本，停止填写")
    zip_key = mapping.get("zip_code", "zip_code")
    if zip_key in parameters:
        value = parameters[zip_key]
        if not isinstance(value, str) or not value.strip() or len(value) > 32 \
                or any(ord(char) < 32 for char in value):
            raise BillingCardDetailsReview("银行卡 ZIP code 必须为有效单行文本，停止填写")
        result["zip_code"] = value.strip()
    return result


CARD_SCAN = r"""({marker}) => {
    const visible = e => {
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=text=>(text || '').replace(/\s+/g,' ').trim();
    const hasText=(root,text)=>Array.from(root.querySelectorAll('h1,h2,h3,span,div'))
        .some(e=>visible(e) && clean(e.innerText)===text);
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(e=>
        visible(e) && hasText(e,'Debit or credit card') && hasText(e,'Card details'));
    const roots=dialogs.filter(e=>!dialogs.some(child=>child!==e && e.contains(child)));
    if(roots.length!==1) return {ready:false,reason:roots.length?'ambiguous_dialog':'missing_dialog'};
    const root=roots[0],fields={};
    for(const [field,label] of [['name_on_card','Name on card'],['card_number','Card number'],['expiry','MM/YY'],['cvv','CVV'],['zip_code','ZIP code']]) {
        const labels=Array.from(root.querySelectorAll('label')).filter(e=>visible(e) && clean(e.textContent)===label);
        if(field==='zip_code' && labels.length===0) continue;
        if(labels.length!==1) return {ready:false,reason:(labels.length?'ambiguous_':'missing_')+field};
        const id=labels[0].getAttribute('for');
        const inputs=Array.from(root.querySelectorAll('input')).filter(e=>id && e.id===id && visible(e));
        if(inputs.length!==1) return {ready:false,reason:(inputs.length?'ambiguous_':'missing_')+field};
        const input=inputs[0];
        if(input.type!==(field==='cvv'?'password':'text')) return {ready:false,reason:'ambiguous_input_type'};
        const errorId=input.getAttribute('aria-errormessage');
        const error=errorId && document.getElementById(errorId);
        fields[field]={value:input.value, invalid:input.getAttribute('aria-invalid')==='true'
            || !input.validity.valid || !!(error && visible(error) && clean(error.innerText))};
        input.setAttribute('data-billing-card-control',marker+'-'+field);
    }
    const alert=Array.from(root.querySelectorAll('[role="alert"]')).some(e=>visible(e) && clean(e.innerText));
    root.setAttribute('data-billing-card-dialog',marker);
    return {ready:true,marker,fields,validation_error:alert};
}"""


def _read_card_details(page, timeout):
    deadline = time.monotonic() + timeout
    while True:
        state = page.evaluate(CARD_SCAN, {"marker": uuid.uuid4().hex})
        if state.get("ready"):
            return state
        if state.get("reason", "").startswith("ambiguous") or time.monotonic() >= deadline:
            raise BillingCardDetailsReview("无法唯一识别银行卡信息输入框")
        time.sleep(0.1)


def _control(page, state, field):
    return page.locator(f'[data-billing-card-control="{state["marker"]}-{field}"]')


def _same_value(field, current, target):
    if field == "card_number":
        # Meta 在卡号分组间使用 NBSP 等 Unicode 空格；仅忽略空白和连字符。
        return re.sub(r"[\s-]", "", current) == target
    if field == "expiry":
        return re.sub(r"\s", "", current) == target
    if field == "name_on_card":
        return " ".join(current.split()).casefold() == " ".join(target.split()).casefold()
    return current == target


def _ensure_editable(control):
    if not control.is_enabled() or not control.is_editable() or control.get_attribute("aria-disabled") == "true":
        raise BillingCardDetailsReview("银行卡输入框不可填写，停止操作")


def fill_card_details(page, parameters, field_map=None, timeout=15):
    """填写四项及可见 ZIP code；结果仅含字段名和状态，不点击 Save。"""
    targets = card_details_targets(parameters, field_map)
    changed = []
    try:
        initial = _read_card_details(page, timeout)
        for field in initial["fields"]:
            if field not in targets:
                raise BillingCardDetailsReview("银行卡表单需要 ZIP code，但任务未提供邮编，停止填写")
            if not _same_value(field, initial["fields"][field]["value"], targets[field]):
                _ensure_editable(_control(page, initial, field))
        for field in (*CARD_FIELDS, "zip_code"):
            state = _read_card_details(page, timeout)
            if field not in state["fields"]:
                continue
            if field not in targets:
                raise BillingCardDetailsReview("银行卡表单需要 ZIP code，但任务未提供邮编，停止填写")
            if _same_value(field, state["fields"][field]["value"], targets[field]):
                continue
            control = _control(page, state, field)
            _ensure_editable(control)
            control.fill(targets[field], timeout=timeout * 1000)
            control.blur(timeout=timeout * 1000)
            deadline = time.monotonic() + timeout
            while True:
                verified = _read_card_details(page, timeout)
                if _same_value(field, verified["fields"][field]["value"], targets[field]):
                    break
                if time.monotonic() >= deadline:
                    raise BillingCardDetailsReview(f"银行卡 {field} 填写后的结果未确认，停止操作")
                time.sleep(0.1)
            changed.append(field)
        # 给失焦后页面校验留出时间，检查所有已出现的输入框；不输出报错原文。
        time.sleep(0.25)
        final = _read_card_details(page, timeout)
        if any(field not in targets or not _same_value(field, value["value"], targets[field])
               for field, value in final["fields"].items()):
            raise BillingCardDetailsReview("银行卡信息复核不一致，停止后续操作")
        if final["validation_error"] or any(value["invalid"] for value in final["fields"].values()):
            raise BillingCardDetailsReview("银行卡页面存在校验错误，停止后续操作")
    except PlaywrightError:
        # 浏览器异常可能包含 fill 的参数或页面原文，禁止传递异常链。
        raise BillingCardDetailsReview("银行卡填写或页面校验结果不明确，停止操作") from None
    return {"matched": True, "changed": changed, "validation": "no_visible_errors", "save_clicked": False}


CARD_DONE_SCAN = r"""({marker}) => {
    const visible = e => {
        if(!e || !e.isConnected) return false;
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
            && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean=text=>(text||'').replace(/\s+/g,' ').trim();
    const buttons=Array.from(document.querySelectorAll('button,[role="button"]')).filter(e=>
        visible(e) && clean(e.getAttribute('aria-label') || e.innerText)==='Done'
        && e.getAttribute('data-billing-pre-save-done')!==marker);
    const scoped=buttons.filter(e=>e.closest('[role="dialog"],dialog'));
    if(scoped.length!==1) return {ready:false,reason:scoped.length?'ambiguous_done':'missing_done'};
    const button=scoped[0],root=button.closest('[role="dialog"],dialog');
    if(Array.from(root.querySelectorAll('input:not([type="button"]):not([type="submit"]),textarea,select,[contenteditable="true"]')).some(visible))
        return {ready:false,reason:'verification_or_card_inputs'};
    if(Array.from(root.querySelectorAll('[aria-invalid="true"]')).some(visible))
        return {ready:false,reason:'validation_error'};
    button.setAttribute('data-billing-card-done',marker);
    return {ready:true};
}"""


def click_card_done(page, submission, timeout=30, ready_timeout=None, before_click=None):
    """仅在本次 Save 后点击新出现的弹窗 Done 一次；最终绑卡结果仍待核查。"""
    marker = submission.get("done_marker")
    if submission.get("save_clicked") is not True or submission.get("save_step") not in (
            "card_form_exited", "card_done_ready") or not isinstance(marker, str) or not marker:
        raise BillingCardDetailsReview("本次银行卡 Save 结果未确认，停止点击 Done")
    wait_seconds = timeout if ready_timeout is None else ready_timeout
    deadline = time.monotonic() + wait_seconds
    next_notice = time.monotonic() + 15
    original = None
    try:
        while True:
            state = page.evaluate(CARD_DONE_SCAN, {"marker": marker})
            if state.get("reason") in ("ambiguous_done", "verification_or_card_inputs", "validation_error"):
                raise BillingCardDetailsReview("Save 后的 Done 不唯一或页面仍需校验、验证，停止待核查")
            if state.get("ready"):
                button = page.locator(f'[data-billing-card-done="{marker}"]').and_(page.locator(":visible"))
                if button.count() == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true":
                    break
            if time.monotonic() >= deadline:
                raise BillingCardDetailsReview("Save 后未等到唯一可见且启用的 Done，停止待核查")
            if time.monotonic() >= next_notice:
                print("Save 已提交，仍在等待 Done 加载并启用；不会重复提交 Save。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(0.1)
        original = button.element_handle()
        try:
            if before_click is not None:
                before_click()
            button.click(timeout=timeout * 1000)
            outcome = page.wait_for_function(r"""({original,marker}) => {
                const visible=e=>{
                    if(!e || !e.isConnected) return false;
                    const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                    return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
                        && s.display!=='none' && s.visibility!=='hidden';
                };
                const clean=text=>(text||'').replace(/\s+/g,' ').trim();
                const remaining=Array.from(document.querySelectorAll('button,[role="button"]')).some(e=>
                    visible(e) && clean(e.getAttribute('aria-label') || e.innerText)==='Done'
                    && e.closest('[role="dialog"],dialog') && e.getAttribute('data-billing-pre-save-done')!==marker);
                return !visible(original) && !remaining;
            }""", arg={"original": original, "marker": marker}, timeout=timeout * 1000)
            outcome.dispose()
        except PlaywrightError:
            raise BillingCardDetailsReview("银行卡 Done 已尝试点击，界面退出结果不确定；停止且不重复点击，待核查") from None
    except PlaywrightError:
        raise BillingCardDetailsReview("Save 后的 Done 控件或页面无法确认，停止待核查") from None
    finally:
        if original is not None:
            try:
                original.dispose()
            except PlaywrightError:
                pass
    return {"done_clicked": True, "done_step": "done_interface_exited", "binding_status": "needs_review"}


def click_card_save(page, parameters, field_map=None, timeout=30, result_timeout=None, before_click=None):
    """复核全部可见字段后提交一次；界面退出仅表示已提交，结果仍待核查。"""
    targets = card_details_targets(parameters, field_map)
    deadline = time.monotonic() + timeout
    original = None
    done_marker = uuid.uuid4().hex
    enabled_seen = False
    try:
        while True:
            state = _read_card_details(page, timeout)
            if any(field not in targets or not _same_value(field, value["value"], targets[field])
                   for field, value in state["fields"].items()):
                raise BillingCardDetailsReview("银行卡信息与任务不一致，停止点击 Save")
            if state["validation_error"] or any(value["invalid"] for value in state["fields"].values()):
                raise BillingCardDetailsReview("银行卡页面存在校验错误，停止点击 Save")
            dialog = page.locator(f'[data-billing-card-dialog="{state["marker"]}"]')
            button = dialog.get_by_role("button", name="Save", exact=True).and_(page.locator(":visible"))
            if button.count() > 1:
                raise BillingCardDetailsReview("银行卡弹窗的可见 Save 按钮不唯一，停止提交")
            if button.count() == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true":
                if enabled_seen:
                    break
                # 启用状态可能在读取字段之后改变；首次看到启用后重新读取和复核。
                enabled_seen = True
                continue
            enabled_seen = False
            if time.monotonic() >= deadline:
                raise BillingCardDetailsReview("未等到银行卡弹窗内唯一且启用的 Save 按钮，未提交")
            time.sleep(0.1)
        original = dialog.element_handle()
        # 排除 Save 之前已存在的其他 Done，不操作无关弹窗。
        page.evaluate(r"""marker => {
            const clean=text=>(text||'').replace(/\s+/g,' ').trim();
            for(const e of document.querySelectorAll('button,[role="button"]')) {
                const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                if(!e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
                    && s.display!=='none' && s.visibility!=='hidden'
                    && clean(e.getAttribute('aria-label') || e.innerText)==='Done')
                    e.setAttribute('data-billing-pre-save-done',marker);
            }
        }""", done_marker)
        try:
            if before_click is not None:
                before_click()
            button.click(timeout=timeout * 1000)
            wait_seconds = timeout if result_timeout is None else result_timeout
            result_deadline = time.monotonic() + wait_seconds
            next_notice = time.monotonic() + 15
            print(f"银行卡 Save 已点击一次，正在等待页面处理；最多等待 {wait_seconds:g} 秒，不会重复提交。", flush=True)
            check_result = r"""({original,marker}) => {
                const visible = e => {
                    if(!e || !e.isConnected) return false;
                    const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                    return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0
                        && s.display!=='none' && s.visibility!=='hidden';
                };
                const clean=text=>(text||'').replace(/\s+/g,' ').trim();
                const hasText=(root,text)=>Array.from(root.querySelectorAll('h1,h2,h3,span,div'))
                    .some(e=>visible(e) && clean(e.innerText)===text);
                const forms=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(e=>
                    visible(e) && hasText(e,'Debit or credit card') && hasText(e,'Card details'));
                if(forms.some(root=>Array.from(root.querySelectorAll('input')).some(e=>visible(e)
                    && (e.getAttribute('aria-invalid')==='true' || !e.validity.valid))
                    || Array.from(root.querySelectorAll('[role="alert"]')).some(e=>{
                        const text=clean(e.innerText);
                        const processing=/^This could take a few minutes\. Don['’]t close this screen(?:\.{3}|…)?$/i.test(text);
                        return visible(e) && text && !processing;
                    })))
                    return 'validation_error';
                if(!visible(original) && forms.length===0) return 'card_form_exited';
                const scanDone = """ + CARD_DONE_SCAN + r""";
                if(scanDone({marker}).ready && !forms.some(root=>Array.from(root.querySelectorAll('input')).some(visible)))
                    return 'card_done_ready';
                return false;
            }"""
            while True:
                remaining = result_deadline - time.monotonic()
                if remaining <= 0:
                    raise PlaywrightTimeout("银行卡提交等待超时")
                try:
                    outcome = page.wait_for_function(check_result,
                        arg={"original": original, "marker": done_marker}, timeout=min(remaining, 1) * 1000)
                    break
                except PlaywrightTimeout:
                    if time.monotonic() >= result_deadline:
                        raise
                    if time.monotonic() >= next_notice:
                        print("银行卡 Save 已提交，页面仍在处理；继续等待，不会重复提交。", flush=True)
                        next_notice = time.monotonic() + 15
            try:
                status = outcome.json_value()
            finally:
                outcome.dispose()
        except PlaywrightError:
            raise BillingCardDetailsReview("银行卡 Save 已尝试提交，结果不确定；停止且不重复点击，待核查") from None
        if status == "validation_error":
            raise BillingCardDetailsReview("银行卡 Save 已点击，页面返回校验错误；停止且不重复提交，待核查")
        return {"save_clicked": True, "save_step": status, "done_marker": done_marker,
                "binding_status": "needs_review"}
    except PlaywrightError:
        raise BillingCardDetailsReview("银行卡 Save 控件或页面无法确认，停止提交") from None
    finally:
        if original is not None:
            try:
                original.dispose()
            except PlaywrightError:
                pass


def fill_card_details_and_save(page, parameters, field_map=None, timeout=30):
    result = fill_card_details(page, parameters, field_map, timeout)
    result.update(click_card_save(page, parameters, field_map, timeout))
    return result


def fill_card_details_save_and_done(page, parameters, field_map=None, timeout=30):
    result = fill_card_details_and_save(page, parameters, field_map, timeout)
    result.update(click_card_done(page, result, timeout))
    return result
