"""手动第三种：按尾号设置默认卡，关闭提示并核查最终 Default 标记。"""
from shared.paths import PROJECT_ROOT

import argparse

from billing.card_check import check_parameters, check_in_environment
from billing.card_check_server import guard_environment
from billing.test_log import enable_file_logging, emit as print


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--last4', help='目标尾号；省略时从本机 TEST_PUSH 卡号提取')
    parser.add_argument('--account-id', help='账户 code；默认使用当前手动测试账户')
    parser.add_argument('--bm-code', help='业务 ID；默认使用当前手动测试业务')
    parser.add_argument('--environment-id', help='默认使用当前手动测试环境')
    args = parser.parse_args(argv)
    try:
        from billing.manual import TEST_PUSH, load_manual_test_payload
        payload = dict(TEST_PUSH) if args.last4 is not None else load_manual_test_payload()
        if args.account_id is not None:
            payload['code'] = args.account_id
        if args.bm_code is not None:
            payload['bm_code'] = args.bm_code
        if args.environment_id is not None:
            payload['environment_ids'] = [args.environment_id]
        if args.last4 is not None:
            # 显式尾号覆盖本机卡配置，仅用于第三种定位，不带完整卡片数据。
            for field in ('card_no', 'cvv', 'expired_at'):
                payload.pop(field, None)
            payload['card_last4'] = args.last4
        parameters = check_parameters(payload)
        if len(parameters['environment_ids']) != 1:
            raise ValueError('手动核对请指定一个环境')
        path = enable_file_logging(PROJECT_ROOT / 'logs' / 'bank-card-check-test.log')
        print(f'开始第三种测试；日志：{path}；各步骤只点击一次，Done 关闭后最多等待两分钟核查目标 Default 及其他卡默认标记消失。', flush=True)
        result = check_in_environment(parameters['environment_ids'][0], parameters, guard_environment)
        print('设置默认卡成功：目标尾号唯一，Done 已关闭，目标卡有 Default 且其他卡没有默认标记；环境和页面已保留。' if result['matched'] else '列表加载核对完成，目标卡尾号未匹配，未点击三个点。', flush=True)
        print('本次第三种步骤已结束，环境及页面已保留。', flush=True)
        return 0 if result['matched'] else 2
    except Exception:
        print('第三种步骤未完成或结果待核查，已停止自动操作；请查看日志与保留的页面，勿重复提交。', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
