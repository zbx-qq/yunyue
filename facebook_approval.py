"""只批准 Removed-user 类型的指定邮箱请求，有限处理常见 TOTP 弹窗。"""

import json
import logging
import re
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import Error as PlaywrightError

from approval_queue import ReviewRequired, RetryableTaskError
from browser_control import bounded_browser_call
from totp_support import extract_totp_candidates, generate_totp

LOGGER = logging.getLogger("automation")
DIAGNOSTICS_DIR = Path(__file__).resolve().parent / "work" / "approval_diagnostics"
TWO_FACTOR_SCREENSHOTS = Path(r"C:\Users\Admin\Desktop\工作日志")
SHANGHAI = timezone(timedelta(hours=8))


def normalize_email(value):
    if not isinstance(value, str) or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", value.strip()):
        raise ValueError("temp_email 必须为有效的目标邮箱")
    return value.strip().lower()


REQUEST_SCAN = r"""({email,marker}) => {
    const visible = e => {
        if(e.closest('[hidden],[aria-hidden="true"]')) return false;
        const r=e.getBoundingClientRect(), s=getComputedStyle(e);
        return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';
    };
    const clean = s => s.replace(/\s+/g,' ').trim();
    const pattern = /\bRemoved user requested to add\s+([^\s<>]+@[^\s<>]+)\s+to this business\b/gi;
    const addresses = e => Array.from(clean(e.textContent || '').matchAll(pattern),m=>m[1].toLowerCase());
    const matchesEmail = e => {
        const match=/^Removed user requested to add\s+([^\s<>]+@[^\s<>]+)\s+to this business\b/i.exec(clean(e.textContent || ''));
        return !!match && match[1].toLowerCase()===email;
    };
    const tab = Array.from(document.querySelectorAll('[role="tab"]')).find(e =>
        visible(e) && e.getAttribute('aria-selected')==='true' &&
        (e.getAttribute('aria-label')==='Needs review' || /^Needs review(?:\s+\d+)?$/.test(clean(e.textContent))));
    if(!tab) return {ready:false};
    const buttons = Array.from(document.querySelectorAll('button,[role="button"]'))
        .filter(e=>visible(e) && clean(e.innerText)==='Respond');
    const nodes=Array.from(document.querySelectorAll('div,span,p,td,a,[role="row"],[role="listitem"]'))
        .filter(e=>visible(e) && matchesEmail(e));
    const descriptions=nodes.filter(e=>!Array.from(e.children).some(child=>matchesEmail(child)));
    const targets=[];
    for(const description of descriptions) {
        const d=description.getBoundingClientRect();
        for(const button of buttons) {
            const b=button.getBoundingClientRect();
            // 必须位于同一请求行；不能把另一行的 Respond 与目标描述拼在一起。
            if(Math.max(d.top,b.top)>Math.min(d.bottom,b.bottom)+8) continue;
            let row=button.parentElement;
            while(row && !row.contains(description)) row=row.parentElement;
            if(!row || row===document.body || row===document.documentElement) continue;
            if(buttons.filter(e=>row.contains(e)).length!==1) continue;
            if(addresses(row).length!==1) continue;
            if(!targets.includes(button)) targets.push(button);
        }
    }
    if(descriptions.length===1 && targets.length===1 && marker) targets[0].setAttribute('data-auto-respond',marker);
    const empty=/\bno\s+(?:pending\s+)?requests\b|\bnothing\s+to\s+review\b|\byou\s+have\s+no\s+(?:pending\s+)?requests\b|\byou\s+(?:don't|do not)\s+have\s+(?:any\s+)?(?:pending\s+)?requests\b/i.test(document.body.innerText);
    const loading=Array.from(document.querySelectorAll('[role="progressbar"],[aria-busy="true"]')).some(visible);
    return {ready:!loading && (buttons.length>0 || empty),descriptions:descriptions.length,targets:targets.length,empty};
}"""


CHALLENGE_SCAN = r"""({marker}) => {
    const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return !e.closest('[hidden],[aria-hidden="true"]') && r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';};
    // srcdoc/同源 iframe 中的控件可能有尺寸，但外层 iframe 已隐藏。
    if(window.frameElement && !visible(window.frameElement)) return {kind:'none'};
    const clean=s=>(s||'').replace(/\s+/g,' ').trim();
    const cue=/authenticator|authentication app|authentication code|two[- ]factor|two[- ]step verification|2fa|验证器|身份验证应用|双重验证|双因素|两步验证/i;
    const generic=/verification code|security code|confirm your identity|verify your identity|验证码|确认身份|验证身份/i;
    const dialogs=Array.from(document.querySelectorAll('[role="dialog"],dialog')).filter(visible);
    let root=dialogs.find(e=>cue.test(e.innerText) || generic.test(e.innerText));
    const allInputs=Array.from(document.querySelectorAll('input')).filter(e=>visible(e) && !['hidden','password','submit','button','checkbox','radio'].includes(e.type));
    const specific=e=>e.autocomplete==='one-time-code' || /approvals_code|totp|otp_code|auth(?:entication)?_code/i.test((e.name||'')+' '+(e.id||''));
    // 用浏览器的 label 关联找到动态 ID 输入框，不依赖 Meta 的 class 或固定 ID。
    const codeLabel=e=>Array.from(e.labels || []).some(label=>visible(label) && /^(?:code|authentication code|verification code|security code|验证码|验证代码)$/i.test(clean(label.innerText || label.textContent)));
    const codeish=e=>codeLabel(e) || specific(e) || [6,8].includes(e.maxLength) || /code|验证码/i.test((e.name||'')+' '+(e.getAttribute('aria-label')||'')+' '+(e.getAttribute('placeholder')||''));
    const verifying=/\b(?:verifying|checking) (?:your |the )?code\b|正在(?:验证|校验).{0,8}(?:代码|验证码)|验证码验证中/i;
    if(!root && (allInputs.some(specific) || (cue.test(document.body.innerText) &&
        (allInputs.some(codeish) || verifying.test(document.body.innerText))))) root=document.body;
    if(!root) return {kind:'none'};
    const text=clean(root.innerText);
    if(/too many (?:attempts|codes|tries)|try again later|temporarily blocked|尝试次数过多|稍后再试|暂时.*限制/i.test(text)) return {kind:'blocked'};
    if(/(?:we|we've|we have) (?:sent|texted)|code (?:was )?sent to|已发送.*(?:手机|邮箱)|向.*(?:手机|邮箱).*发送|短信验证码/i.test(text)) return {kind:'unsupported'};
    const inputs=allInputs.filter(e=>root.contains(e));
    const labeled=inputs.filter(codeLabel);
    const strong=inputs.filter(specific);
    let selected=labeled.length ? labeled : (strong.length ? strong : (cue.test(text) ? inputs.filter(e=>['text','tel','number'].includes(e.type)) : []));
    // Meta 提交后会用“Verifying your code”和转圈取代输入框，这不是未知验证方式。
    const progress=Array.from(root.querySelectorAll('[role="progressbar"],[aria-busy="true"]')).some(visible);
    if(cue.test(text) && (verifying.test(text) || (selected.length===0 && progress))) return {kind:'verifying'};
    const split=selected.length===6 && selected.every(e=>e.maxLength===1);
    if(selected.length!==1 && !split) return {kind:'unknown'};
    if(!cue.test(text)) return {kind:'unknown'};
    let buttons=Array.from(root.querySelectorAll('button,[role="button"],input[type="submit"]')).filter(e=>visible(e)
        && /^(?:continue|confirm|verify|verify code|submit|next|继续|确认|验证|验证代码|提交|下一步)$/i.test(clean(e.innerText || e.value)));
    let loading=false;
    if(buttons.length===0) { buttons=Array.from(root.querySelectorAll('[data-auto-otp-submit]')).filter(visible); loading=true; }
    if(buttons.length!==1) return {kind:'unknown'};
    selected.forEach((e,i)=>e.setAttribute('data-auto-otp-input',marker+'-'+i));
    buttons[0].setAttribute('data-auto-otp-submit',marker);
    const invalid=/(?:incorrect|invalid|wrong|doesn't match|did not match|not correct).{0,60}(?:code|number)|(?:code|number).{0,60}(?:incorrect|invalid|wrong|not correct|doesn't match)|验证码.{0,30}(?:错误|无效|不正确)|(?:错误|无效).{0,20}验证码/i.test(text);
    // 未填验证码时 Continue 通常禁用，不能因此阻止填写；提交后的等待仍检查按钮状态。
    const input_busy=loading || buttons[0].getAttribute('aria-busy')==='true' || selected.some(e=>e.disabled || e.readOnly);
    const busy=input_busy || buttons[0].disabled || buttons[0].getAttribute('aria-disabled')==='true';
    return {kind:'totp',inputs:selected.length,invalid,busy,input_busy};
}"""


def _redact(text, secrets=(), codes=()):
    for value in secrets:
        if value:
            text = re.sub(r"\s*".join(re.escape(char) for char in value), "[REDACTED]", text, flags=re.I)
    for value in codes:
        if value:
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"\b(?:[A-Z2-7]{4}\s+){3,}[A-Z2-7]{4}\b|\b[A-Z2-7]{32,104}\b", "[SECRET]", text)
    return re.sub(r"\b\d{6,8}\b", "[CODE]", text)


class TwoFactorHandler:
    def __init__(self, page, remark_provider, task_id, diagnostics_dir=DIAGNOSTICS_DIR,
                 timeout=30, clock=time.time, sleeper=time.sleep, attempt_budget=None,
                 environment_id=None, screenshot_dir=TWO_FACTOR_SCREENSHOTS):
        self.page, self.remark_provider, self.task_id = page, remark_provider, task_id
        self.diagnostics_dir, self.timeout = Path(diagnostics_dir), timeout
        self.clock, self.sleep = clock, sleeper
        self.candidates = None
        self.attempts = 0
        self.attempt_budget = attempt_budget if attempt_budget is not None else {"attempts": 0}
        self.codes = []
        self.verified = None
        self.pages = [page]
        self.environment_id = environment_id or "unknown-environment"
        self.screenshot_dir = Path(screenshot_dir)
        self.screenshot_session = None
        self.screenshot_sequence = 0
        self.challenge_page = None
        self.challenge_active = False
        self.confirm_started = False
        page.on("popup", self._popup)

    def _popup(self, page):
        if page not in self.pages:
            self.pages.append(page)
            page.on("popup", self._popup)

    def inspect(self):
        unknown = None
        scanned, unavailable = False, False
        for page in list(self.pages):
            if page.is_closed():
                continue
            for frame in page.frames:
                marker = uuid.uuid4().hex
                try:
                    state = bounded_browser_call(frame, 'evaluate', CHALLENGE_SCAN, {"marker": marker})
                except PlaywrightError:
                    unavailable = True
                    continue  # 导航中的 frame 下一次再检查。
                scanned = True
                if state["kind"] == "unknown":
                    unknown = {**state, "frame": frame, "marker": marker}
                elif state["kind"] != "none":
                    return {**state, "frame": frame, "marker": marker}
        return unknown or {"kind": "unavailable" if unavailable and not scanned else "none"}

    def diagnostics(self, reason):
        identifier = f"task-{self.task_id}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        directory = self.diagnostics_dir / identifier
        directory.mkdir(parents=True, exist_ok=True)
        secrets = [c.secret for c in self.candidates or []]
        records = []
        for index, page in enumerate(self.pages):
            if page.is_closed():
                continue
            for frame in page.frames:
                try:
                    record = bounded_browser_call(frame, 'evaluate', r"""() => ({
                        text:document.body.innerText.slice(0,6000),
                        controls:Array.from(document.querySelectorAll('input,button,[role="button"],[role="dialog"]')).slice(0,150).map(e=>({
                            tag:e.tagName,role:e.getAttribute('role'),type:e.getAttribute('type'),
                            name:e.getAttribute('name'),id:e.id,autocomplete:e.getAttribute('autocomplete'),
                            placeholder:e.getAttribute('placeholder'),label:e.getAttribute('aria-label'),
                            surface:e.getAttribute('data-surface')
                        }))})""")
                    location = urlsplit(frame.url)
                    record["url"] = f"{location.scheme}://{location.netloc}{location.path}"
                    records.append(json.loads(_redact(json.dumps(record, ensure_ascii=False), secrets, self.codes)))
                except (PlaywrightError, ValueError):
                    continue
        (directory / "page-structure.json").write_text(
            json.dumps({"reason": reason, "frames": records}, ensure_ascii=False, indent=2), encoding="utf-8")
        return directory

    def capture_2fa_step(self, step, state=None):
        """仅记录已检测到的 2FA 关键步骤，截图失败不改变审批结果。"""
        if state and state.get("frame"):
            self.challenge_page = state["frame"].page
        if self.challenge_page is None:
            return
        try:
            now = datetime.now(SHANGHAI)
            if self.screenshot_session is None:
                safe = lambda value: re.sub(r"[^\w.-]", "_", str(value))[:100]
                self.screenshot_session = (self.screenshot_dir / now.strftime("%Y-%m-%d") /
                    f"task-{safe(self.task_id)}" / f"environment-{safe(self.environment_id)}" /
                    f"{now:%H%M%S}-{uuid.uuid4().hex[:8]}")
                self.screenshot_session.mkdir(parents=True, exist_ok=True)
            page = self.challenge_page
            if page.is_closed():
                LOGGER.warning("2FA 步骤截图未保存：%s，验证页面已关闭", step)
                return
            for frame in page.frames:
                bounded_browser_call(frame, 'evaluate', r"""({secrets,codes}) => {
                    for(const e of document.querySelectorAll('[data-auto-2fa-redact]')) e.removeAttribute('data-auto-2fa-redact');
                    const patterns=secrets.map(s=>new RegExp(s.split('').join('\\s*'),'i'));
                    const sensitive=t=>patterns.some(p=>p.test(t)) || codes.some(c=>t.includes(c)) || /\b(?:[A-Z2-7]{4}\s+){3,}[A-Z2-7]{4}\b|\b[A-Z2-7]{32,104}\b/.test(t);
                    for(const e of document.querySelectorAll('div,span,p,pre,code,a,label')) {
                        if(sensitive(e.innerText||'') && !Array.from(e.children).some(c=>sensitive(c.innerText||''))) e.setAttribute('data-auto-2fa-redact','true');
                    }
                }""", {"secrets": [c.secret for c in self.candidates or []], "codes": self.codes})
            self.screenshot_sequence += 1
            path = self.screenshot_session / f"{self.screenshot_sequence:03d}-{now:%H%M%S%f}-{step}.png"
            page.screenshot(path=str(path), full_page=False,
                mask=[frame.locator('input,textarea,[data-auto-2fa-redact]') for frame in page.frames], timeout=3000)
            LOGGER.info("2FA 步骤截图已保存：%s", path)
        except (OSError, PlaywrightError):
            # 不输出 Playwright 原异常，避免夹带验证码、页面内容或密钥。
            LOGGER.warning("2FA 步骤截图保存失败：%s", step)

    def stop(self, reason, retryable=False):
        LOGGER.error('停止审批：%s', reason)
        # 未发生 2FA 的普通审批结果只保存文字诊断，不生成截图。
        if self.challenge_active:
            self.capture_2fa_step("验证异常或超时")
        try:
            directory = self.diagnostics(reason)
            reason += f"；诊断信息：{directory}"
        except OSError:
            reason += "；诊断信息保存失败"
        error = RetryableTaskError if retryable and not self.challenge_active and not self.confirm_started else ReviewRequired
        raise error(reason) from None

    def handle_if_present(self):
        try:
            return self._handle()
        except PlaywrightError:
            # Playwright fill 的异常包含输入值，禁止把原异常放入日志或结果。
            self.stop("2FA 页面在填写或提交过程中变化，需要核查")

    def _handle(self):
        state = self.inspect()
        if state["kind"] == "none":
            return False
        self.challenge_active = True
        self.capture_2fa_step("检测到验证页面", state)
        if state['kind'] in ('verifying', 'unavailable'):
            deadline = time.monotonic() + self.timeout
            LOGGER.info('2FA 正在验证或跳转，等待页面给出明确结果，不再次提交验证码')
            self.capture_2fa_step('正在验证-等待结果', state)
            while state['kind'] in ('verifying', 'unavailable') and time.monotonic() < deadline:
                self.sleep(0.15)
                state = self.inspect()
            if state['kind'] == 'none':
                self.capture_2fa_step('验证页面退出-继续核查业务页')
                self.challenge_active = False
                LOGGER.info('2FA 验证界面已退出，继续核查目标页面')
                return True
            if state['kind'] in ('verifying', 'unavailable'):
                self.stop('2FA 正在验证或跳转但等待超时，结果需要核查')
        if state["kind"] == "unknown":
            # 给分步渲染的验证弹窗少量时间，仍不明确时保存诊断并停止。
            render_deadline = time.monotonic() + min(2, self.timeout)
            while state["kind"] in ("unknown", "unavailable") and time.monotonic() < render_deadline:
                self.sleep(0.15)
                state = self.inspect()
            if state["kind"] == "none":
                self.challenge_active = False
                return False
        if state["kind"] != "totp":
            self.stop("2FA 页面未识别、要求其他验证方式或限制了尝试")
        ready_deadline = time.monotonic() + self.timeout
        while state.get("input_busy", state.get("busy")):
            if time.monotonic() >= ready_deadline:
                self.stop("2FA 输入框持续不可用或验证页面仍在加载")
            self.sleep(0.15)
            state = self.inspect()
            if state["kind"] == "none":
                self.capture_2fa_step("验证页面退出")
                self.challenge_active = False
                return True
            if state["kind"] != "totp":
                self.stop("2FA 等待输入时页面无法识别")
        if self.candidates is None:
            try:
                self.candidates = extract_totp_candidates(self.remark_provider(), limit=2)
            except Exception:
                self.stop("无法读取当前环境备注中的 2FA 候选")
        if not self.candidates:
            self.stop("当前环境备注中没有符合格式的 2FA 候选")
        # 整个任务最多提交两次；只有明确的新错误才尝试下一个候选。
        order = [self.verified] if self.verified is not None else list(range(len(self.candidates)))
        for candidate_index in order:
            if self.attempts >= 2 or self.attempt_budget["attempts"] >= 2:
                self.stop("2FA 已达到本任务两次尝试上限")
            candidate = self.candidates[candidate_index]
            if state["inputs"] not in (1, candidate.digits):
                self.stop("2FA 输入框数量与验证码位数不符")
            self.capture_2fa_step(f"候选{candidate_index + 1}-填写前", state)
            timestamp = self.clock()
            remaining = candidate.period - timestamp % candidate.period
            if remaining < 5:
                self.sleep(remaining + 0.2)
                timestamp = self.clock()
            code = generate_totp(candidate, timestamp)
            if code in self.codes:
                self.sleep(candidate.period - timestamp % candidate.period + 0.2)
                code = generate_totp(candidate, self.clock())
            baseline_invalid = state["invalid"]
            marker, frame = state["marker"], state["frame"]
            self.attempts += 1
            self.attempt_budget['attempts'] += 1
            persist = self.attempt_budget.get('persist')
            if persist:
                try:
                    persist(self.attempt_budget['attempts'])
                except Exception:
                    self.stop('2FA 尝试次数保存失败，停止填写验证码')
            self.codes.append(code)
            for index in range(state["inputs"]):
                frame.locator(f'[data-auto-otp-input="{marker}-{index}"]').fill(
                    code if state["inputs"] == 1 else code[index], timeout=10000)
            self.capture_2fa_step(f"候选{candidate_index + 1}-填写后")
            # 填写新码会清除上一候选的错误；截图期间页面可能已完成渲染。
            # 在提交前记录错误是否已清除，避免漏掉立即返回的新错误。
            filled_state = bounded_browser_call(frame, 'evaluate', CHALLENGE_SCAN, {"marker": marker})
            baseline_invalid = filled_state.get("invalid", baseline_invalid)
            LOGGER.info("2FA 验证码已填写，等待可见的 Continue 按钮启用")
            try:
                # Playwright 同时等待原生 disabled 和 aria-disabled 解除。
                frame.locator(f'[data-auto-otp-submit="{marker}"]').click(timeout=self.timeout * 1000)
            except PlaywrightError:
                self.stop("2FA 验证码已填写，但 Continue 未能启用或点击结果无法确定，需要核查")
            LOGGER.info("已提交第 %s 次 2FA 候选验证码，等待明确结果", self.attempts)
            self.capture_2fa_step(f"候选{candidate_index + 1}-点击Continue后")
            deadline, error_cleared = time.monotonic() + self.timeout, not baseline_invalid
            unknown_since = None
            verifying_seen = False
            while time.monotonic() < deadline:
                current = self.inspect()
                if current["kind"] == "none":
                    self.verified = candidate_index
                    self.capture_2fa_step("验证页面退出-继续核查业务页")
                    self.challenge_active = False
                    LOGGER.info("2FA 验证界面已退出，继续核查目标页面")
                    return True
                if current['kind'] in ('verifying', 'unavailable'):
                    unknown_since = None
                    if not verifying_seen:
                        LOGGER.info('2FA 已提交，页面正在验证或跳转，继续等待明确结果')
                        self.capture_2fa_step('正在验证-等待结果', current)
                        verifying_seen = True
                    self.sleep(0.15)
                    continue
                if current["kind"] == "unknown":
                    unknown_since = unknown_since or time.monotonic()
                    if time.monotonic() - unknown_since < min(2, self.timeout):
                        self.sleep(0.15)
                        continue
                if current["kind"] != "totp":
                    self.stop("2FA 提交后页面无法识别或已限制尝试")
                unknown_since = None
                if current.get("busy"):
                    self.sleep(0.15)
                    continue
                if not current["invalid"]:
                    error_cleared = True
                elif error_cleared:
                    self.capture_2fa_step(f"候选{candidate_index + 1}-验证码错误", current)
                    state = current
                    break
                self.sleep(0.15)
            else:
                self.stop("2FA 提交后没有得到明确结果，不继续尝试其他候选")
        self.stop("已尝试可用的 2FA 候选但验证未通过")


def wait_until(predicate, handler, reason, timeout, retryable=False):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if handler.handle_if_present():
            deadline = time.monotonic() + timeout
        result = predicate()
        if result:
            return result
        handler.sleep(0.15)
    handler.stop(reason, retryable=retryable)


def scan_requests(page, email, marker=None):
    return page.evaluate(REQUEST_SCAN, {"email": email, "marker": marker})


def run_approval(page, task, before_confirm, remark_provider, confirm_selector,
                 requests_url, timeout=30, diagnostics_dir=DIAGNOSTICS_DIR, attempt_budget=None, environment_id=None):
    email = normalize_email(task.get("temp_email"))
    handler = TwoFactorHandler(page, remark_provider, task["id"], diagnostics_dir, timeout,
                               attempt_budget=attempt_budget, environment_id=environment_id)
    try:
        return _approval_steps(page, email, before_confirm, handler, confirm_selector, requests_url, timeout)
    except PlaywrightError:
        handler.stop("审批页面定位、点击或导航中断", retryable=not handler.confirm_started)


def _check_business(page, requests_url, handler):
    expected, actual = urlsplit(requests_url), urlsplit(page.url)
    expected_id = parse_qs(expected.query).get('business_id')
    if expected_id and (actual.hostname != expected.hostname or parse_qs(actual.query).get('business_id') != expected_id):
        handler.stop('当前页面业务 ID 与任务 bm_code 不一致，禁止审批')


def _review_tab(page, handler, requests_url, timeout):
    tab = page.get_by_role("tab", name="Needs review", exact=True)
    # 登录验证退出后可能落到首页，回到本任务的 Requests URL 一次。
    deadline, navigated_back = time.monotonic() + timeout, False
    while not tab.is_visible():
        handled = handler.handle_if_present()
        if handled:
            deadline = time.monotonic() + timeout
        if handled and not tab.is_visible() and not navigated_back:
            page.goto(requests_url, wait_until="domcontentloaded", timeout=45000)
            navigated_back = True
        if time.monotonic() >= deadline:
            handler.stop("无法进入 Needs review，请检查登录或验证页面")
        handler.sleep(0.15)
    handler.handle_if_present()
    if tab.get_attribute("aria-selected") != "true":
        tab.click(timeout=10000)
    _check_business(page, requests_url, handler)
    return tab


def _approval_steps(page, email, before_confirm, handler, confirm_selector, requests_url, timeout):
    tab = _review_tab(page, handler, requests_url, timeout)
    marker = uuid.uuid4().hex
    state = wait_until(lambda: (s if (s := scan_requests(page, email, marker)).get("ready") else None),
                       handler, "待审核列表未得到明确加载状态", timeout, retryable=True)
    if state["descriptions"] > 1 or state["targets"] > 1:
        handler.stop("存在多个相同类型和邮箱的请求，需要人工核查")
    if state["descriptions"] == 1 and state["targets"] != 1:
        handler.stop("找到目标请求描述，但无法确定同一行的 Respond")
    if state["targets"] == 0:
        LOGGER.warning("未找到匹配 Removed-user 类型和目标邮箱的请求")
        return "no_match"
    _check_business(page, requests_url, handler)
    page.locator(f'[data-auto-respond="{marker}"]').click(timeout=10000)
    LOGGER.info("已点击匹配目标请求行的 Respond")

    detail = page.get_by_role("button", name="Approve", exact=True).and_(page.locator(f":not({confirm_selector})"))
    wait_until(lambda: detail.is_visible(), handler, "无法找到唯一的详情 Approve 按钮", timeout, retryable=True)
    detail.click(timeout=10000)
    confirm = page.locator(confirm_selector)
    wait_until(lambda: confirm.is_visible(), handler, "最终 Approve 弹窗未出现", timeout, retryable=True)
    _check_business(page, requests_url, handler)
    handler.confirm_started = True
    before_confirm()
    confirm.click(timeout=10000)
    wait_until(lambda: not confirm.is_visible(), handler, "最终 Approve 处理结果不确定", timeout)
    # 弹窗隐藏之后，2FA 可能稍后才出现；这段时间持续检查验证界面。
    settle = time.monotonic() + 1
    while time.monotonic() < settle:
        handler.handle_if_present()
        handler.sleep(0.15)
    handler.handle_if_present()
    page.reload(wait_until="domcontentloaded", timeout=45000)
    wait_until(lambda: tab.is_visible(), handler, "刷新后未回到审核页面，不能确认审批成功", timeout)
    if tab.get_attribute("aria-selected") != "true":
        tab.click(timeout=10000)
    _check_business(page, requests_url, handler)
    final = wait_until(lambda: (s if (s := scan_requests(page, email)).get("ready") else None),
                       handler, "刷新后列表未加载，审批结果需要核查", timeout)
    if final["descriptions"] != 0:
        handler.stop("刷新后目标请求仍在 Needs review 中，审批结果需要核查")
    LOGGER.info("刷新确认目标请求已从 Needs review 消失，审批完成")
    return "completed"


def verify_approval_result(page, task, remark_provider, confirm_selector, requests_url,
                           timeout=30, attempt_budget=None, environment_id=None):
    """最终提交后的恢复流程只读请求列表，绝不点击 Respond 或 Approve。"""
    handler = TwoFactorHandler(page, remark_provider, task['id'], timeout=timeout,
                               attempt_budget=attempt_budget, environment_id=environment_id)
    handler.confirm_started = True
    email = normalize_email(task.get('temp_email'))
    try:
        _review_tab(page, handler, requests_url, timeout)
        state = wait_until(lambda: (s if (s := scan_requests(page, email)).get('ready') else None),
                           handler, '恢复连接后列表未明确加载，审批结果待核查', timeout)
        _check_business(page, requests_url, handler)
        return state['descriptions'] == 0
    except PlaywrightError:
        handler.stop('恢复连接后仍无法读取审批结果，需要核查')
