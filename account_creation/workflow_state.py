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


STEPS = ('profile', 'avatar', 'cover', 'settings', 'entry', 'account', 'password',
         'method', 'key', 'remark', 'code', 'next', 'done', 'home')
META = {'key_digest', 'remark_digest'}
OPTIONAL = {'remember_password', 'totp_reauth'}


def _completed(step, status):
    return status == 'done' or (step == 'password' and status == 'skipped')


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class WorkflowState:
    def __init__(self, environment_id, identity, *, directory=None):
        root = Path(directory) if directory is not None else PROJECT_ROOT / 'work/account_creation/workflows'
        self.path = root / (digest(environment_id) + '.json')
        self.record = {'version': 1, 'identity': identity, 'steps': {}, 'meta': {}, 'optional': {},
                       'completed_on': None}
        self.existed = self.path.exists()
        if self.existed:
            try:
                self.record = json.loads(self.path.read_text(encoding='utf-8'))
                r = self.record
                if (not isinstance(r, dict) or not {'version', 'identity', 'steps', 'meta'} <= set(r)
                        or set(r) - {'version', 'identity', 'steps', 'meta', 'optional', 'completed_on'}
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
                if r['completed_on'] is not None and (
                        not valid_completion_date(r['completed_on']) or r['steps'].get('home') != 'done'):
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
        if step == 'home' and status == 'done' and self.status('home') != 'done':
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
        return next((s for s in STEPS if not _completed(s, self.status(s))), None)
