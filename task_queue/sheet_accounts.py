"""Google 表格账号来源；凭据只在请求和任务内存中使用，不打印响应原文。"""
import hashlib
import json
import re
import time
from datetime import date
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests


class SheetError(RuntimeError):
    pass


class SheetReadUnavailable(SheetError):
    """只读请求的临时网络故障；不能据此执行缓存中的账号资料。"""


READ_RETRY_DELAYS = (5, 10, 20)


def email_key(email):
    if not isinstance(email, str) or not re.fullmatch(r'[^\s@]+@[^\s@]+', email.strip()):
        raise SheetError('邮箱格式无效')
    return email.strip().casefold()


def serial_number(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+', value) or not value.strip('0'):
        raise SheetError('AdsPower 数字编号无效，不能使用环境 ID 或表格行号替代')
    return value


def completion_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise SheetError('需要首次业务完成日期 YYYY-MM-DD，不能用回填重试日期代替')
    try:
        date.fromisoformat(value)
    except ValueError:
        raise SheetError('业务完成日期无效') from None
    return value


@dataclass(frozen=True, repr=False)
class SheetAccount:
    task_id: str
    fingerprint: str
    email: str = field(repr=False)
    config: dict = field(repr=False)

    def __repr__(self):
        return f'SheetAccount(task_id={self.task_id!r})'


def account_from_row(source, row, *, group_id='0'):
    if not isinstance(row, dict) or row.get('status') != 'NEW' or str(row.get('adsPowerId', '')).strip():
        raise SheetError('记录不是 NEW 且编号为空的待创建账号')
    email = email_key(row.get('email'))
    password, name, proxy = row.get('email_password'), row.get('name'), row.get('proxy')
    if not isinstance(password, str) or not password or '|' in password:
        raise SheetError('邮箱密码无效')
    if not isinstance(name, str) or len(name.split()) != 2:
        raise SheetError('姓名必须包含名和姓两个词')
    # 两种四段 SOCKS5 均归一为同一配置；原格式密码允许包含冒号。
    if not isinstance(proxy, str):
        raise SheetError('SOCKS5 代理格式无效')
    parts = proxy.split(':', 3)
    if len(parts) != 4:
        raise SheetError('SOCKS5 代理需要主机:端口:用户名:密码')
    host, port, user, secret = parts
    if not re.fullmatch(r'[0-9]+', port):
        # 用户名:密码:主机:端口；从右拆保留密码中的冒号。
        tail = proxy.rsplit(':', 2)
        if len(tail) == 3 and ':' in tail[0] and re.fullmatch(r'[0-9]+', tail[2]):
            credentials, host, port = tail
            user, secret = credentials.split(':', 1)
    if (not host or any(c.isspace() or c in '/@?#' for c in host)
            or not re.fullmatch(r'[0-9]+', port) or not 1 <= int(port) <= 65535
            or bool(user) != bool(secret)):
        raise SheetError('SOCKS5 代理字段无效')
    task_id = 'account-' + hashlib.sha256((source + '\0' + email).encode()).hexdigest()
    # 与原手动批量的邮箱摘要命名一致，避免来源切换造成无关配置冲突。
    account_digest = hashlib.sha256(email.encode()).hexdigest()
    config = {'name': 'batch-' + account_digest[:20], 'group_id': str(group_id),
              'remark': email, 'email_password': password, 'full_name': ' '.join(name.split()),
              'proxy': {'host': host, 'port': int(port), 'username': user, 'password': secret}}
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return SheetAccount(task_id, fingerprint, email, config)


class SheetClient:
    def __init__(self, url, token, spreadsheet_id, sheet='Sheet1', *, session=None):
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.hostname != 'script.google.com'
                or not re.fullmatch(r'/macros/s/[A-Za-z0-9_-]+/exec', parsed.path)
                or parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise SheetError('需要 Google Apps Script 正式 /exec 地址')
        if not isinstance(token, str) or not token or not spreadsheet_id or not sheet:
            raise SheetError('Google 来源和鉴权配置缺失')
        self.url, self._token = url, token
        self.source = str(spreadsheet_id) + '/' + str(sheet)
        self.session = session or requests.Session()

    def call(self, action, **data):
        if action not in ('read', 'read_pending'):
            # 写入仍由原持久化回填机制处理，网络含糊时不在此重发。
            return self._call_once(action, **data)
        for attempt in range(len(READ_RETRY_DELAYS) + 1):
            try:
                return self._call_once(action, **data)
            except SheetReadUnavailable:
                if attempt == len(READ_RETRY_DELAYS):
                    raise
                delay = READ_RETRY_DELAYS[attempt]
                print(f'Google表格读取暂时失败，{delay}秒后重试 {attempt + 1}/{len(READ_RETRY_DELAYS)}', flush=True)
                time.sleep(delay)

    def _call_once(self, action, **data):
        temporary = SheetReadUnavailable if action in ('read', 'read_pending') else SheetError
        try:
            response = self.session.post(self.url, json={'token': self._token, 'action': action, **data},
                                         timeout=(10, 60), allow_redirects=True)
            response.raise_for_status()
            result = response.json()
        except requests.Timeout:
            raise temporary('Google 表格请求超时，未确认操作结果') from None
        except requests.exceptions.SSLError:
            raise SheetError('Google 表格安全连接验证失败，请检查证书和网络') from None
        except requests.ConnectionError:
            raise temporary('Google 表格连接失败，未确认操作结果') from None
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            suffix = str(status) if type(status) is int else '未知'
            error_type = temporary if type(status) is int and (status in (404, 429) or 500 <= status <= 599) else SheetError
            raise error_type('Google 表格返回 HTTP ' + suffix + '，未确认操作结果') from None
        except (requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError):
            raise temporary('Google 表格响应传输中断，未确认操作结果') from None
        except ValueError:
            raise temporary('Google 表格返回非JSON内容，请检查网络或Google部署访问权限；未确认操作结果') from None
        except requests.RequestException:
            raise SheetError('Google 表格请求失败，未确认操作结果') from None
        if not isinstance(result, dict) or result.get('success') is not True:
            # 不输出对方 error 原文，防止异常消息夹带密码/代理资料。
            code = result.get('error_code') if isinstance(result, dict) else None
            known = {'duplicate_email', 'email_not_found', 'number_conflict', 'invalid_number',
                     'unauthorized', 'busy', 'internal', 'unsupported_action',
                     'invalid_date', 'date_conflict', 'invalid_page_result', 'page_result_conflict',
                     'invalid_ad_id', 'ad_id_conflict', 'sheet_schema', 'schema_changed', 'verification_failed'}
            raise SheetError('Google 接口拒绝：' + (code if code in known else '请检查部署版本和服务端执行日志'))
        if result.get('apiVersion') != 'v5' or result.get('source') != self.source:
            raise SheetError('Google 接口版本或表格来源不一致')
        return result

    def pending(self, *, group_id='0', through_row=None):
        if through_row is not None and (type(through_row) is not int or through_row < 2):
            raise SheetError('指定实际行范围无效')
        records, seen, offset, total = [], set(), 0, None
        previous_row, reached = 1, False
        while True:
            data = self.call('read_pending', limit=100, offset=offset)
            rows, count, more = data.get('rows'), data.get('total'), data.get('hasMore')
            if (not isinstance(rows, list) or type(count) is not int or count < 0
                    or type(more) is not bool or len(rows) > 100
                    or data.get('offset') != offset or (total is not None and total != count)):
                raise SheetError('表格分页变化或响应无效，本次未导入')
            total = count
            for row in rows:
                if through_row is not None:
                    number = row.get('rowNumber') if isinstance(row, dict) else None
                    if type(number) is not int or number <= previous_row:
                        raise SheetError('来源实际行号顺序无效，停止指定范围读取')
                    previous_row = number
                    reached |= number >= through_row
                    if number > through_row:
                        continue
                account = account_from_row(self.source, row, group_id=group_id)
                if account.task_id in seen:
                    raise SheetError('待创建邮箱重复，本次未导入')
                seen.add(account.task_id)
                records.append(account)
            offset += len(rows)
            if offset > total or (more and (not rows or offset >= total)) or (not more and offset != total):
                raise SheetError('表格分页不完整，本次未导入')
            if not more or reached:
                return records

    def read_account(self, email):
        data = self.call('read', email=email_key(email), limit=2, offset=0)
        rows = data.get('rows')
        if 'ad_account_id' not in data.get('features', []):
            rows = [row for row in self.read_rows() if email_key(row.get('email')) == email_key(email)]
            if len(rows) != 1:
                raise SheetError('补采邮箱未能唯一核对')
            return rows[0]
        if (not isinstance(rows, list) or len(rows) != 1 or data.get('total') != 1 or data.get('hasMore') is not False
                or email_key(rows[0].get('email')) != email_key(email)):
            raise SheetError('请发布广告 ID 回填脚本，或核对唯一邮箱')
        return rows[0]

    def read_rows(self):
        rows, seen, offset, total, previous = [], set(), 0, None, 1
        while True:
            data = self.call('read', limit=100, offset=offset)
            page, count, more = data.get('rows'), data.get('total'), data.get('hasMore')
            if (not isinstance(page, list) or type(count) is not int or type(more) is not bool
                    or count < 0 or len(page) > 100 or data.get('offset') != offset
                    or total is not None and count != total):
                raise SheetError('表格分页变化，停止补采')
            total = count
            for row in page:
                key = email_key(row.get('email'))
                number = row.get('rowNumber')
                if key in seen or type(number) is not int or number <= previous:
                    raise SheetError('表格邮箱重复或行号顺序无效，停止补采')
                seen.add(key)
                previous = number
                rows.append(row)
            offset += len(page)
            if offset > total or more and (not page or offset >= total) or not more and offset != total:
                raise SheetError('表格分页不完整，停止补采')
            if not more:
                return rows

    def write_page_result(self, email, environment_serial, value):
        if value not in ('','无法创建主页'):
            raise SheetError('主页结果无效')
        current=self.read_account(email)
        expected=str(current.get('adsPowerId','')).strip()
        if expected and (environment_serial is None or expected != serial_number(str(environment_serial))):
            raise SheetError('主页回填的原环境编号不匹配')
        result=self.call('update_page',email=email_key(email),expected_serial=expected,
                         expected_page_result=current.get('page_creation_result',''),page_creation_result=value)
        row=result.get('row')
        if (not isinstance(row,dict) or email_key(row.get('email'))!=email_key(email)
                or str(row.get('adsPowerId','')).strip()!=expected or row.get('page_creation_result')!=value
                or result.get('updatedFields')!=['page_creation_result']):
            raise SheetError('主页结果未得到一致回读，只能重试回填')

    def write_failed_ad_account_id(self, email, value, environment_serial):
        """Only fill accountId; accept an empty sheet serial or the verified original environment serial."""
        row = self.read_account(email)
        expected = str(row.get('adsPowerId', '')).strip()
        if expected and (environment_serial is None or expected != serial_number(environment_serial)):
            raise SheetError('广告账户回填的原环境编号不匹配')
        self.write_ad_account_id(email, value, expected)

    def write_ad_account_id(self, email, value, expected_serial):
        from account_creation.ad_account_id import account_id
        value = account_id(value)
        number = '' if expected_serial == '' else serial_number(expected_serial)
        result = self.call('update_ad_id', email=email_key(email), ad_account_id=value, expected_serial=number)
        row = result.get('row')
        if (not isinstance(row, dict) or email_key(row.get('email')) != email_key(email)
                or row.get('ad_account_id') != value or str(row.get('adsPowerId', '')).strip() != number
                or result.get('updatedFields') != ['ad_account_id']):
            raise SheetError('广告账户 ID 未得到一致回读，只能重试回填')

    def write_result(self, email, number, completed_on, *, page_creation_result=''):
        number = serial_number(number)
        completed_on = completion_date(completed_on)
        if page_creation_result not in ('', '无法创建主页'):
            raise SheetError('主页创建结果无效')
        updates = {'adsPowerId': number, 'completed_on': completed_on}
        if page_creation_result:
            updates['page_creation_result'] = page_creation_result
        result = self.call('update', email=email, updates=updates)
        row = result.get('row')
        if (not isinstance(row, dict) or email_key(row.get('email')) != email_key(email)
                or str(row.get('adsPowerId', '')).strip() != number
                or row.get('completed_on') != completed_on
                or page_creation_result and row.get('page_creation_result') != page_creation_result):
            raise SheetError('编号和完成日期未得到一致回读确认，只能重试回填')
