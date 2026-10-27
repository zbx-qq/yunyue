"""Create Page提交过程的固定事件日志；不保存页面、姓名、URL或异常原文。"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4
from account_creation.page_submit_fallback import valid_screenshot_path


EVENTS = {
    'prepare_started': '开始准备主页表单', 'prepare_passed': '主页表单准备完成',
    'precheck_started': '开始提交前复核', 'precheck_passed': '提交前复核通过',
    'precheck_failed': '提交前复核未通过，尚未调用点击',
    'checkpoint_started': '开始保存提交尝试检查点', 'checkpoint_saved': '提交尝试检查点已保存',
    'checkpoint_state_saved': '提交尝试状态已落盘，尚未调用点击',
    'observer_arm_started': '开始启用提交结果监视', 'observer_armed': '提交结果监视已启用',
    'observer_failed': '提交结果监视初始化或启用失败，尚未调用点击',
    'checkpoint_failed': '检查点保存未确认，尚未调用点击',
    'recheck_started': '开始点击前最终复核', 'recheck_passed': '点击前最终复核通过',
    'recheck_failed': '点击前最终复核未通过，尚未调用点击',
    'click_started': '开始调用Create Page点击', 'click_returned': '点击调用正常返回，尚未确认创建成功',
    'click_failed': '点击调用抛出异常，需按页面点击事件确认送达情况',
    'click_obscured': '点击等待报告指针被遮挡',
    'click_timeout': '点击调用超时，需核对是否已收到页面点击事件',
    'click_control_error': '点击控制调用异常，需核对是否已收到页面点击事件',
    'click_observed': '已观察到页面收到真实Create Page点击事件',
    'click_not_observed': '本页尚未观察到真实点击事件，不能据此断言请求未发送',
    'click_unknown': '点击事件观测已丢失或不可用，送达结果不明',
    'waiting': '等待Step 1或已知平台拒绝提示', 'step1_confirmed': 'Step 1及原任务创建成功证据确认通过',
    'result_evidence_passed': '创建结果的页面证据已复核通过，开始保存状态',
    'result_save_failed': '创建结果状态保存未确认',
    'retry_budget_exhausted': '首次点击加三次重新点击仍未确认Step1，开始截图留证',
    'screenshot_started': '开始保存Step1未确认截图',
    'screenshot_saved': 'Step1未确认截图已保存', 'screenshot_failed': '截图保存失败，保留失败不回填完成',
    'exhausted_recorded': '已保存截图及无法创建主页结束状态，交由原流程回填编号和日期',
    'platform_account_too_new': '捕获平台提示：账号太新',
    'platform_too_many_pages': '捕获平台提示：近期创建尝试过多',
    'platform_generic_location_name': '捕获平台提示：主页名称被判为通用地名，不允许创建',
    'platform_already_managed_page_name': '捕获平台提示：已管理同名主页，不允许使用原名称创建',
    'platform_creation_error': '捕获平台提示：其他主页创建错误',
    'restriction_recorded': '已按原规则保存无法创建主页结果',
    'resume_check': '恢复原提交断点，先核查Step1或平台拒绝，再按预算重新点击',
    'retry_click': '尚未进入Step1，重新复核原表单并点击Create Page',
    'result_check_failed': '已看到后续步骤，但完整创建成功证据未核对通过',
    'failed': '本次提交或结果核查失败',
}
FAILURES = {
    'page_submit_prepare', 'page_submit_precheck', 'page_submit_checkpoint',
    'page_submit_recheck', 'page_submit_click_unobserved', 'page_submit_click_uncertain',
    'page_submit_no_transition', 'page_submit_platform_error', 'page_submit_unconfirmed',
    'page_submit_result_mismatch',
    'page_submit_observer',
    'page_submit_result_save',
    'page_submit_screenshot',
}


class PageSubmitLog:
    def __init__(self, workflow_path):
        self.path = Path(workflow_path).parent / 'page_submissions' / (Path(workflow_path).stem + '.jsonl')
        self.attempt = uuid4().hex
        self.click_started = self.click_returned = False
        self.previous_failure = None
        self.warned = False
        try:
            if self.path.exists():
                # Only fixed diagnostic codes from our own log may survive a retry.
                with self.path.open('rb') as handle:
                    handle.seek(max(0, self.path.stat().st_size - 65536))
                    tail = handle.read().decode('utf-8', errors='replace').splitlines()
                for line in reversed(tail):
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(item, dict) and item.get('event') == 'failed'
                            and isinstance(item.get('reason'), str) and item['reason'] in FAILURES):
                        self.previous_failure = item['reason']
                        break
        except OSError:
            pass

    def __call__(self, event, *, reason=None, screenshot=None):
        if event not in EVENTS or reason is not None and reason not in FAILURES:
            raise ValueError('提交日志事件无效')
        if screenshot is not None and (event != 'screenshot_saved' or not valid_screenshot_path(screenshot)):
            raise ValueError('提交日志截图路径无效')
        self.click_started |= event == 'click_started'
        self.click_returned |= event == 'click_returned'
        item = {'time': datetime.now(timezone.utc).isoformat(), 'attempt': self.attempt, 'event': event}
        if reason is not None:
            item['reason'] = reason
        if screenshot is not None:
            item['screenshot'] = screenshot
        print(f'Create Page[{self.path.stem[:12]}]：{EVENTS[event]}'
              + (f'；{reason}' if reason else '') + (f'；{screenshot}' if screenshot else ''), flush=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8') as handle:
                handle.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            # Diagnostic storage must not cause a new business submit or change its outcome.
            if not self.warned:
                print('Create Page过程日志落盘失败，请保留当前终端输出', flush=True)
                self.warned = True
