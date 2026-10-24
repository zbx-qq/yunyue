"""Test only a dedicated example.invalid row; never start account creation."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

import requests


def main():
    parser = argparse.ArgumentParser(description='只测试专用测试行，不运行账号任务')
    parser.add_argument('--config', type=Path, default=Path(os.environ.get('LOCALAPPDATA', '.')) /
                        'Yunyue/deployment/account-queue.json')
    parser.add_argument('--email', default='yunyue-write-test-20261022@example.invalid')
    parser.add_argument('--write', action='store_true', help='写入专用行F/G/H；省略只检查')
    args = parser.parse_args()
    email = args.email.strip().casefold()
    if not email.startswith('yunyue-write-test') or not email.endswith('@example.invalid'):
        parser.error('仅允许 yunyue-write-test 开头、@example.invalid 结尾的专用测试邮箱')
    number = '999999999'
    with requests.Session() as session:
        session.trust_env = False
        try:
            google = json.loads(args.config.read_text(encoding='utf-8-sig'))['google']

            def call(action, **values):
                response = session.post(google['url'], json={'token': google['token'],
                    'action': action, **values}, timeout=(10, 60), allow_redirects=True)
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict) or result.get('success') is not True:
                    code = result.get('error_code') if isinstance(result, dict) else None
                    known = {'email_not_found', 'duplicate_email', 'page_result_conflict',
                             'number_conflict', 'date_conflict', 'invalid_fields', 'invalid_page_result'}
                    raise RuntimeError('接口拒绝：' + (code if code in known else '请检查Google部署版本'))
                expected = str(google['spreadsheet_id']) + '/' + google.get('sheet', 'Sheet1')
                if result.get('source') != expected or result.get('apiVersion') != 'v5':
                    raise RuntimeError('接口来源或版本不一致，已停止')
                return result

            def read_all():
                records, offset = [], 0
                while True:
                    result = call('read', limit=100, offset=offset)
                    rows = result.get('rows')
                    if not isinstance(rows, list) or result.get('offset') != offset:
                        raise RuntimeError('分页响应无效')
                    records.extend(rows)
                    if not result.get('hasMore'):
                        return records
                    if not rows:
                        raise RuntimeError('分页响应不完整')
                    offset += len(rows)

            def is_test(row):
                return str(row.get('email', '')).strip().casefold() == email

            def digest(rows):
                raw = json.dumps([r for r in rows if not is_test(r)], sort_keys=True,
                                 ensure_ascii=False).encode()
                return hashlib.sha256(raw).hexdigest()

            before = read_all()
            matches = [r for r in before if is_test(r)]
            if len(matches) != 1:
                raise RuntimeError('未找到唯一测试行。请在Sheet1表末新增：A=' + email + '，其余列留空')
            row = matches[0]
            if str(row.get('adsPowerId', '')).strip() not in ('', number):
                raise RuntimeError('测试行已有其他编号，已停止，未写入')
            if row.get('page_creation_result') not in (None, '', '无法创建主页'):
                raise RuntimeError('测试行已有其他Page结果，已停止，未写入')
            if not args.write:
                print('测试行检查通过；添加 --write 才会写入F/G/H。')
                return 0
            day = row.get('completed_on') or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
            call('update', email=email, updates={'adsPowerId': number, 'completed_on': day,
                                                'page_creation_result': '无法创建主页'})
            after = read_all()
            matches = [r for r in after if is_test(r)]
            if (len(matches) != 1 or matches[0].get('status') != row.get('status')
                    or str(matches[0].get('adsPowerId')) != number
                    or matches[0].get('completed_on') != day
                    or matches[0].get('page_creation_result') != '无法创建主页'):
                raise RuntimeError('写入未得到完整回读确认；不自动重试，请查看专用测试行')
            unchanged = digest(before) == digest(after)
            print(json.dumps({'写入并回读成功': True, '测试行号': matches[0].get('rowNumber'),
                '编号': number, '完成日期': day, 'Page': '无法创建主页',
                '其他公开记录保持一致': unchanged, '账号任务已启动': False}, ensure_ascii=False, indent=2))
            return 0 if unchanged else 2
        except RuntimeError as error:
            print(str(error))
        except (OSError, KeyError, ValueError, requests.RequestException):
            print('配置读取或Google请求失败；未输出密钥，不自动重试写入。')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
