"""按任务目标设置账单地区信息，复核后可继续 Next。"""

import re
import time
import unicodedata
import uuid

from approval_queue import ReviewRequired


# 账单国家和货币固定；时区通过任务参数指定。
BILLING_COUNTRY = "United States of America"
BILLING_CURRENCY = "US Dollars"
LOCATION_FIELD_MAP = {"country": "country", "currency": "currency", "timezone": "timezone"}
LOCATION_FIELDS = tuple(LOCATION_FIELD_MAP)


class BillingLocationReview(ReviewRequired):
    """参数、页面或选择结果不明确时停止，等待核查。"""


def normalized_location_text(value):
    return " ".join(unicodedata.normalize("NFKC", value).replace("−", "-").split()).casefold()


def timezone_offset(value, embedded=False):
    """将 GMT/UTC 偏移转为分钟；具体选项只提取括号中的偏移。"""
    if not isinstance(value, str):
        return None
    text = normalized_location_text(value)
    pattern = r"(?:gmt|utc)\s*([+-])\s*(\d{1,2}):(\d{2})"
    match = re.search(r"\(" + pattern + r"\)", text) if embedded else re.fullmatch(pattern, text)
    if match is None:
        return None
    hour, minute = int(match[2]), int(match[3])
    if hour > 14 or minute > 59 or (hour == 14 and minute != 0):
        return None
    return (hour * 60 + minute) * (-1 if match[1] == "-" else 1)


def location_targets(parameters, field_map=None, value_aliases=None):
    """国家固定美国、货币固定美元；读取并验证任务指定的时区。"""
    if not isinstance(parameters, dict):
        raise BillingLocationReview("地区设置任务参数必须为对象")
    mapping = LOCATION_FIELD_MAP if field_map is None else field_map
    aliases = value_aliases or {}
    result = {}
    for field in LOCATION_FIELDS:
        if field in ("country", "currency"):
            result[field] = BILLING_COUNTRY if field == "country" else BILLING_CURRENCY
            continue
        key = mapping.get(field)
        value = parameters.get(key) if isinstance(key, str) else None
        if not isinstance(value, str) or not value.strip() or len(value) > 250:
            raise BillingLocationReview(f"缺少或无法识别目标 {field}，停止设置")
        value = " ".join(value.split())
        configured = {normalized_location_text(k): v for k, v in aliases.get(field, {}).items()}
        value = configured.get(normalized_location_text(value), value)
        if not isinstance(value, str) or not value.strip() or len(value) > 250:
            raise BillingLocationReview(f"{field} 的目标值映射无效")
        if field == "timezone" and re.fullmatch(r"(?:(?:GMT|UTC)\s*)?[+-]?\d{1,2}(?::?\d{2})?|GMT|UTC", value, re.I):
            if parameters.get("timezone_offset_mode") is not True or timezone_offset(value) is None:
                raise BillingLocationReview("时区必须明确到具体选项，或通过推送模式指定有效 GMT/UTC 偏移")
        result[field] = " ".join(value.split())
    return result


LOCATION_SCAN = r"""({marker}) => {
    const visible = e => {
        const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return !e.closest('[hidden],[aria-hidden="true"]') && r.width > 0 && r.height > 0
            && s.display !== 'none' && s.visibility !== 'hidden';
    };
    const clean = text => (text || '').replace(/\s+/g, ' ').trim();
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(e =>
        visible(e) && e.innerText.includes('Select location and currency')
        && e.innerText.includes('Country/region') && e.innerText.includes('Set time zone'));
    const roots = dialogs.filter(e => !dialogs.some(child => child !== e && e.contains(child)));
    if (roots.length !== 1) return {ready:false, reason:roots.length ? 'ambiguous_dialog' : 'missing_dialog'};
    const root = roots[0], controls = {}, fields = {};
    for (const [field, label] of [['country','Country/region'],['currency','Currency']]) {
        const matches = Array.from(root.querySelectorAll('[role="combobox"]')).filter(e => {
            const hasLabel = Array.from(e.querySelectorAll('span,label')).some(child => clean(child.textContent) === label);
            return visible(e) && (hasLabel || e.getAttribute('aria-label') === label);
        });
        if (matches.length !== 1) return {ready:false, reason:(matches.length ? 'ambiguous_' : 'missing_') + field};
        controls[field] = matches[0];
        let text = clean(matches[0].innerText);
        if (text.startsWith(label)) text = text.slice(label.length).trim();
        fields[field] = {value:text};
    }
    const headings = Array.from(root.querySelectorAll('span,div,h1,h2,h3,label')).filter(e =>
        visible(e) && clean(e.innerText) === 'Set time zone'
        && !Array.from(e.children).some(child => clean(child.innerText) === 'Set time zone'));
    if (headings.length !== 1) return {ready:false, reason:headings.length ? 'ambiguous_timezone_heading' : 'missing_timezone_heading'};
    let section = headings[0].parentElement, timezone = null;
    while (section && root.contains(section)) {
        let candidates = Array.from(section.querySelectorAll(
            '[role="combobox"],[role="button"],[aria-haspopup="listbox"],button,[tabindex="0"]'
        )).filter(e => visible(e) && e !== controls.country && e !== controls.currency
            && !e.contains(controls.country) && !e.contains(controls.currency)
            && !/^(?:Next|Back|Cancel|Close|Edit|Get started)$/i.test(clean(e.innerText || e.getAttribute('aria-label'))));
        candidates = candidates.filter(e => !candidates.some(child => child !== e && e.contains(child)));
        if (candidates.length === 1) { timezone = candidates[0]; break; }
        if (section === root) break;
        section = section.parentElement;
    }
    if (!timezone) return {ready:false, reason:'ambiguous_timezone'};
    controls.timezone = timezone;
    fields.timezone = {value:clean(timezone.innerText)};
    for (const field of ['country','currency','timezone']) {
        if (!fields[field].value) return {ready:false, reason:'empty_' + field};
        controls[field].setAttribute('data-billing-location-control', marker + '-' + field);
    }
    root.setAttribute('data-billing-location-dialog', marker);
    return {ready:true, marker, fields};
}"""


def read_location_settings(page, timeout=15):
    """只读取指定地区弹窗的三个当前选中值，不读取其他输入框。"""
    deadline = time.monotonic() + timeout
    while True:
        state = page.evaluate(LOCATION_SCAN, {"marker": uuid.uuid4().hex})
        if state.get("ready"):
            return state
        if state.get("reason", "").startswith("ambiguous") or time.monotonic() >= deadline:
            raise BillingLocationReview("无法唯一识别地区、货币、时区编辑控件")
        time.sleep(0.1)


def _control(page, state, field):
    return page.locator(f'[data-billing-location-control="{state["marker"]}-{field}"]')


def _option_list(page, trigger, timeout):
    """优先使用控件动态 aria-controls；缺失时只接受唯一可见的列表。"""
    controlled = trigger.get_attribute("aria-controls")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        boxes = page.get_by_role("listbox").and_(page.locator(":visible")).all()
        if controlled:
            boxes = [box for box in boxes if box.get_attribute("id") == controlled]
        if len(boxes) == 1:
            return boxes[0]
        if len(boxes) > 1:
            raise BillingLocationReview("下拉列表不唯一，停止选择")
        time.sleep(0.1)
    raise BillingLocationReview("未识别到当前控件的可见选项列表")


def select_location_value(page, field, target, timeout=15, offset_mode=False):
    state = read_location_settings(page)
    trigger = _control(page, state, field)
    if not trigger.is_enabled() or trigger.get_attribute("aria-disabled") == "true":
        raise BillingLocationReview(f"{field} 控件不可操作")
    trigger.click(timeout=timeout * 1000)
    box = _option_list(page, trigger, timeout)
    options = box.get_by_role("option").and_(page.locator(":visible"))
    options.first.wait_for(state="visible", timeout=timeout * 1000)
    wanted = normalized_location_text(target)
    texts = options.all_inner_texts()
    offset = timezone_offset(target) if field == "timezone" and offset_mode else None
    if offset is not None:
        matched = [index for index, text in enumerate(texts)
                   if timezone_offset(text, embedded=True) == offset or timezone_offset(text) == offset]
        # 城市不限，按页面顺序选择第一个可用的同偏移选项。
        matched = [index for index in matched if options.nth(index).is_enabled()
                   and options.nth(index).get_attribute("aria-disabled") != "true"]
        if not matched:
            raise BillingLocationReview("未找到可用的目标 GMT/UTC 偏移时区选项，停止选择")
    else:
        matched = [index for index, text in enumerate(texts) if normalized_location_text(text) == wanted]
        if len(matched) != 1:
            raise BillingLocationReview(f"{field} 目标选项缺失或不唯一，停止选择")
    selected_target = " ".join(texts[matched[0]].split())
    wanted = normalized_location_text(selected_target)
    option = options.nth(matched[0])
    if not option.is_enabled() or option.get_attribute("aria-disabled") == "true":
        raise BillingLocationReview(f"{field} 目标选项不可用")
    changed = normalized_location_text(state["fields"][field]["value"]) != wanted
    if changed:
        option.click(timeout=timeout * 1000)
    else:
        trigger.press("Escape", timeout=timeout * 1000)
        box.wait_for(state="hidden", timeout=timeout * 1000)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = read_location_settings(page)
        if normalized_location_text(current["fields"][field]["value"]) == wanted:
            return selected_target, changed
        time.sleep(0.1)
    raise BillingLocationReview(f"{field} 选择后的结果未确认，停止后续操作")


def set_location_settings(page, parameters, field_map=None, value_aliases=None, timeout=15):
    """自动将不同的项改为任务目标，最后复核全部三项；永不点击 Next。"""
    targets = location_targets(parameters, field_map, value_aliases)
    changed = []
    for field in LOCATION_FIELDS:
        # 每次重新读控件，国家变更后货币、时区可能被重置或重新渲染。
        state = read_location_settings(page)
        if field == "timezone" and timezone_offset(targets[field]) is not None:
            current_zone = state["fields"][field]["value"]
            current_offset = timezone_offset(current_zone, embedded=True)
            if current_offset is None:
                current_offset = timezone_offset(current_zone)
            if current_offset == timezone_offset(targets[field]):
                # 推送只指定偏移时，保留已经匹配的具体时区，不另选城市。
                targets[field] = current_zone
            else:
                targets[field], did_change = select_location_value(page, field, targets[field], timeout, offset_mode=True)
                if did_change:
                    changed.append(field)
        elif normalized_location_text(state["fields"][field]["value"]) != normalized_location_text(targets[field]):
            select_location_value(page, field, targets[field], timeout)
            changed.append(field)
    final = read_location_settings(page)
    current = {field: final["fields"][field]["value"] for field in LOCATION_FIELDS}
    mismatches = [field for field in LOCATION_FIELDS
                  if normalized_location_text(current[field]) != normalized_location_text(targets[field])]
    if mismatches:
        raise BillingLocationReview("调整后仍有设置不一致，停止后续操作")
    return {"matched": not mismatches, "mismatches": mismatches,
            "changed": changed, "current": current, "expected": targets}


def click_location_next(page, parameters, field_map=None, value_aliases=None, timeout=15):
    """复核三项目标，点击当前编辑弹窗的 Next 一次，并确认编辑界面退出。"""
    targets = location_targets(parameters, field_map, value_aliases)
    if timezone_offset(targets["timezone"]) is not None:
        raise BillingLocationReview("点击 Next 前必须先确认实际选中的完整时区选项")
    deadline = time.monotonic() + timeout
    while True:
        state = read_location_settings(page, timeout=timeout)
        if any(normalized_location_text(state["fields"][field]["value"])
               != normalized_location_text(targets[field]) for field in LOCATION_FIELDS):
            raise BillingLocationReview("三项设置与任务目标不一致，停止点击 Next")
        dialog = page.locator(f'[data-billing-location-dialog="{state["marker"]}"]')
        button = dialog.get_by_role("button", name="Next", exact=True).and_(page.locator(":visible"))
        count = button.count()
        if count > 1:
            raise BillingLocationReview("当前编辑弹窗的 Next 按钮不唯一")
        if count == 1 and button.is_enabled() and button.get_attribute("aria-disabled") != "true":
            break
        if time.monotonic() >= deadline:
            raise BillingLocationReview("未等到唯一可见且启用的 Next 按钮")
        time.sleep(0.1)

    try:
        button.click(timeout=timeout * 1000)
        # 后续页面步骤尚待配置；这里只确认已退出地区编辑，不能据此认定绑卡成功。
        page.wait_for_function(r"""() => {
            const visible = e => {
                const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                return !e.closest('[hidden],[aria-hidden="true"]') && r.width > 0 && r.height > 0
                    && s.display !== 'none' && s.visibility !== 'hidden';
            };
            return !Array.from(document.querySelectorAll('[role="dialog"],dialog')).some(e =>
                visible(e) && e.innerText.includes('Select location and currency')
                && e.innerText.includes('Country/region') && e.innerText.includes('Set time zone'));
        }""", timeout=timeout * 1000)
    except Exception as exc:
        raise BillingLocationReview("Next 点击或页面转换结果不确定，停止且不重复点击") from exc
    return "location_editor_exited"


def set_location_and_next(page, parameters, field_map=None, value_aliases=None, timeout=15):
    """设置、复核、Next；页面退出地区编辑后停止，等待后续绑卡步骤。"""
    result = set_location_settings(page, parameters, field_map, value_aliases, timeout)
    # 使用本次选择后复核的完整显示值；Next 前仍重新读取三项。
    result["next_step"] = click_location_next(page, result["expected"], timeout=timeout)
    return result
