"""环境锁内使用的持久化进度；不保存账号原文、凭据、URL或页面内容。"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from account_creation.registration import RegistrationReviewRequired
from account_creation.completion_date import beijing_today, valid_completion_date
from shared.paths import PROJECT_ROOT
from account_creation.page_restriction import RESTRICTIONS, NAME_RESTRICTIONS
from account_creation.page_submit_fallback import EXHAUSTED_REASON, valid_screenshot_path, valid_screenshot_file


STEPS = ('profile', 'avatar', 'cover', 'settings', 'entry', 'account', 'password',
         'method', 'key', 'remark', 'code', 'next', 'done', 'home')
META = {'key_digest', 'remark_digest'}
OPTIONAL = {'remember_password', 'totp_reauth'}
PAGE_STEPS = ('avatar', 'profiles', 'entry', 'public_select', 'public_next', 'started',
              'submit', 'contact', 'customize', 'whatsapp', 'audience', 'notifications', 'verify')


def _completed(step, status):
    return status == 'done' or (step == 'password' and status == 'skipped')


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class WorkflowState:
    def __init__(self, environment_id, identity, *, directory=None, require_page_creation=False):
        root = Path(directory) if directory is not None else PROJECT_ROOT / 'work/account_creation/workflows'
        self.path = root / (digest(environment_id) + '.json')
        self.record = {'version': 1, 'identity': identity, 'steps': {}, 'meta': {}, 'optional': {},
                       'completed_on': None, 'page_required': bool(require_page_creation),
                       'page_creation': {'steps': {}, 'page_id': None, 'restriction': None, 'screenshot': None}}
        self.existed = self.path.exists()
        if self.existed:
            try:
                self.record = json.loads(self.path.read_text(encoding='utf-8'))
                r = self.record
                if (not isinstance(r, dict) or not {'version', 'identity', 'steps', 'meta'} <= set(r)
                        or set(r) - {'version', 'identity', 'steps', 'meta', 'optional', 'completed_on',
                                     'page_required', 'page_creation', 'personal_completed_on'}
                        or type(r['version']) is not int or r['version'] != 1 or r['identity'] != identity
                        or not isinstance(r['steps'], dict) or not isinstance(r['meta'], dict)
                        or any(k not in STEPS or v not in ('attempting', 'done', 'skipped')
                               or v == 'skipped' and k != 'password' for k, v in r['steps'].items())
                        or any(k not in META or not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v)
                               for k, v in r['meta'].items())
                        or not isinstance(r.get('optional', {}), dict)
                        or any(k not in OPTIONAL or v not in ('attempting', 'done')
                               for k, v in r.get('optional', {}).items())):
                    raise ValueError
                # 旧版记录没有可选提示处理状态，兼容读取，不改动原步骤顺序。
                r.setdefault('optional', {})
                r.setdefault('completed_on', None)
                if r.get('personal_completed_on') is not None and (
                        not valid_completion_date(r['personal_completed_on']) or r['steps'].get('home') != 'done'):
                    raise ValueError
                # 历史home已完成的记录继续只收尾；未完成记录随生产调用升级。
                r.setdefault('page_required', bool(require_page_creation) and r['steps'].get('home') != 'done')
                r.setdefault('page_creation', {'steps': {}, 'page_id': None})
                p = r['page_creation']
                if isinstance(p, dict):
                    p.setdefault('restriction', None)
                    p.setdefault('screenshot', None)
                if (type(r['page_required']) is not bool or not isinstance(p, dict)
                        or set(p) != {'steps', 'page_id', 'restriction', 'screenshot'} or not isinstance(p['steps'], dict)
                        or p['restriction'] is not None and p['restriction'] not in RESTRICTIONS
                        or (p['restriction'] == EXHAUSTED_REASON
                            and not valid_screenshot_path(p['screenshot'], digest=self.path.stem))
                        or (p['restriction'] != EXHAUSTED_REASON and p['screenshot'] is not None)
                        or any(k not in PAGE_STEPS or v not in ('attempting', 'done') for k, v in p['steps'].items())
                        or (p['page_id'] is not None and (not isinstance(p['page_id'], str)
                            or not re.fullmatch(r'[1-9][0-9]*', p['page_id'])))
                        or (p['steps'] and (not r['page_required'] or r['steps'].get('home') != 'done'))
                        or (p['steps'].get('verify') == 'done' and p['page_id'] is None)
                        or (p['page_id'] is not None and p['steps'].get('notifications') not in ('attempting', 'done'))):
                    raise ValueError
                for index, step in enumerate(PAGE_STEPS):
                    if step in p['steps'] and any(p['steps'].get(s) != 'done' for s in PAGE_STEPS[:index]):
                        raise ValueError
                if r['completed_on'] is not None and (
                        not valid_completion_date(r['completed_on']) or r['steps'].get('home') != 'done'
                        or r['page_required'] and p['steps'].get('verify') != 'done' and not p['restriction']):
                    raise ValueError
                if p['steps'].get('verify') == 'done' and not valid_completion_date(r['completed_on']):
                    raise ValueError
                if p['restriction'] and (not r['page_required'] or r['steps'].get('home') != 'done'
                        or (p['steps'].get('submit') != 'attempting' and
                            not (p['restriction'] in NAME_RESTRICTIONS and p['steps'].get('submit') is None
                                 and all(p['steps'].get(s) == 'done' for s in PAGE_STEPS[:6])))
                        or p['page_id'] is not None
                        or any(s in p['steps'] for s in PAGE_STEPS[7:])
                        or not valid_completion_date(r['completed_on'])):
                    raise ValueError
                # 防止损坏文件把后续步骤伪装为已完成。
                for index, step in enumerate(STEPS):
                    if step in r['steps'] and any(not _completed(p, r['steps'].get(p)) for p in STEPS[:index]):
                        raise ValueError
                if any(k in r['steps'] for k in ('remark', 'code', 'next', 'done', 'home')) and 'key_digest' not in r['meta']:
                    raise ValueError
                if 'totp_reauth' in r['optional'] and r['steps'].get('next') not in ('attempting', 'done'):
                    raise ValueError
            except (OSError, ValueError, TypeError, KeyError):
                raise RegistrationReviewRequired('续跑进度损坏或账号资料已变化，请人工核查；不会重置或重复注册') from None

    def _save(self, record):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as handle:
                temporary = handle.name
                json.dump(record, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            self.record = record
        except OSError:
            raise RegistrationReviewRequired('无法保存续跑进度，已停止；不会绕过记录执行操作') from None
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def status(self, step):
        return self.record['steps'].get(step)

    def finish_personal(self):
        if any(not _completed(step, self.status(step)) for step in STEPS):
            raise RegistrationReviewRequired('个人流程尚未完成，未记录个人完成日')
        if not self.record.get('personal_completed_on'):
            self._save({**self.record, 'personal_completed_on': self.record.get('completed_on') or beijing_today()})
        return self.record['personal_completed_on']

    def mark(self, step, status='done'):
        if (step not in STEPS or status not in ('attempting', 'done', 'skipped')
                or status == 'skipped' and step != 'password'):
            raise RegistrationReviewRequired('续跑步骤无效，未继续')
        index = STEPS.index(step)
        if any(not _completed(p, self.status(p)) for p in STEPS[:index]):
            raise RegistrationReviewRequired('续跑步骤顺序不一致，未继续')
        if _completed(step, self.status(step)) and status != self.status(step):
            raise RegistrationReviewRequired('已完成步骤不能重新执行')
        record = {**self.record, 'steps': {**self.record['steps'], step: status}}
        if (step == 'home' and status == 'done' and self.status('home') != 'done'
                and not self.record['page_required']):
            # 与最后一步同一次原子写盘，消除跨午夜/进程中断后猜测完成日的窗口。
            # 旧记录 home 已完成而日期缺失时，重复核查也不能补成今天。
            record['completed_on'] = beijing_today()
        self._save(record)

    def metadata(self, name, value):
        if name not in META or not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
            raise RegistrationReviewRequired('续跑核查摘要无效，未继续')
        old = self.record['meta'].get(name)
        if old is not None and old != value:
            raise RegistrationReviewRequired('当前设置与已保存核查摘要不同，未继续')
        self._save({**self.record, 'meta': {**self.record['meta'], name: value}})

    def optional_status(self, name):
        return self.record['optional'].get(name)

    def mark_optional(self, name, status):
        if (name not in OPTIONAL or status not in ('attempting', 'done')
                or name == 'totp_reauth' and self.status('next') not in ('attempting', 'done')
                or self.optional_status(name) == 'done' and status != 'done'):
            raise RegistrationReviewRequired('可选提示处理记录无效，未继续')
        self._save({**self.record, 'optional': {**self.record['optional'], name: status}})

    def first_unfinished(self):
        step = next((s for s in STEPS if not _completed(s, self.status(s))), None)
        if (step is None and self.record['page_required'] and self.page_status('verify') != 'done'
                and not self.record['page_creation']['restriction']):
            return 'page_creation'
        return step

    def page_status(self, step):
        return self.record['page_creation']['steps'].get(step)

    def mark_page(self, step, status='done'):
        if (not self.record['page_required'] or self.status('home') != 'done'
                or self.record['page_creation']['restriction']
                or step not in PAGE_STEPS or status not in ('attempting', 'done')
                or (step == 'verify' and status == 'done')
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:PAGE_STEPS.index(step)])
                or self.page_status(step) == 'done' and status != 'done'):
            raise RegistrationReviewRequired('公共主页断点顺序无效，未继续或重置')
        progress = self.record['page_creation']
        self._save({**self.record, 'page_creation': {**progress, 'steps': {**progress['steps'], step: status}}})

    def finish_page_unavailable(self, reason, *, screenshot=None):
        p = self.record['page_creation']
        if (reason not in RESTRICTIONS or not self.record['page_required'] or self.status('home') != 'done'
                or (self.page_status('submit') != 'attempting' and
                    not (reason in NAME_RESTRICTIONS and self.page_status('submit') is None))
                or p['page_id'] is not None
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:6])
                or any(s in p['steps'] for s in PAGE_STEPS[7:])):
            raise RegistrationReviewRequired('主页明确拒绝缺少原提交证据，未记录完成')
        if p['restriction']:
            return
        if reason == EXHAUSTED_REASON:
            if not valid_screenshot_file(screenshot, digest=self.path.stem):
                raise RegistrationReviewRequired('缺少已保存的Step1失败截图，不记录完成')
        elif screenshot is not None:
            raise RegistrationReviewRequired('平台明确拒绝不接受其他截图结果，未记录完成')
        self._save({**self.record, 'page_creation': {**p, 'restriction': reason, 'screenshot': screenshot},
                    'completed_on': beijing_today()})

    def finish_page(self, page_id):
        p = self.record['page_creation']
        if (not self.record['page_required'] or self.status('home') != 'done' or p['restriction']
                or any(self.page_status(s) != 'done' for s in PAGE_STEPS[:-1])
                or not isinstance(page_id, str) or not re.fullmatch(r'[1-9][0-9]*', page_id)
                or p['page_id'] is not None and p['page_id'] != page_id):
            raise RegistrationReviewRequired('公共主页最终ID或前序断点不符，未记录完成')
        if self.page_status('verify') == 'done':
            return
        # 主页ID、最终成功状态及北京时间首个成功日同一次原子写盘，先于关闭。
        self._save({**self.record, 'page_creation': {**p, 'page_id': page_id,
                    'steps': {**p['steps'], 'verify': 'done'}}, 'completed_on': beijing_today()})

    def remember_page_id(self, page_id):
        p = self.record['page_creation']
        if (not self.record['page_required'] or self.status('home') != 'done'
                or self.page_status('notifications') not in ('attempting', 'done')
                or not isinstance(page_id, str) or not re.fullmatch(r'[1-9][0-9]*', page_id)
                or p['page_id'] is not None and p['page_id'] != page_id):
            raise RegistrationReviewRequired('公共主页ID与原记录不一致，未替换或继续')
        if p['page_id'] is None:
            self._save({**self.record, 'page_creation': {**p, 'page_id': page_id}})
