"""模拟生产流程的手动入口：自动判断分支，换卡最后核查目标卡默认标记。"""
from shared.paths import PROJECT_ROOT

import argparse
import logging
import json
import sqlite3
import sys
from pathlib import Path
from contextlib import closing

from billing.binding import build_billing_url, open_billing_pages
from billing.push_payload import push_to_binding_parameters, binding_environment_id
from billing.location import BillingLocationReview, location_targets
from billing.business_info import business_info_targets
from billing.card_details import card_details_targets
from billing.test_secrets import TestCardDataError, load_test_card_data
from billing.test_log import emit as print, enable_file_logging

# {
# 'timezone':'GMT +8:00',//时区
# 'currency_name':'USD',//币种
# 'card_no':'',//卡号
# 'cvv':'',//安全码
# 'expired_at':'',//有效期
# 'code':'',//账户
# 'bm_code':'',//BM id
# 'environment_ids':[
#     'example-environment'
# ],
# 'business_country_code':'US',//国家/地区
# 'business_street':'Beach',//地址
# 'business_city':'Miami',//城市
# 'business_state':'FL',//州/省
# 'business_zip':'33140',//邮编
# }


TEST_PUSH = {
    "timezone": "GMT +8:00", "currency_name": "USD",
    "card_no": "", "cvv": "", "expired_at": "",
    "code": "",
    "business_country_code": "US", "business_street": "Beach",
    "business_city": "Miami", "business_state": "FL", "business_zip": "33140",
    "bm_code": "", "environment_ids": ["example-environment"],
}


def load_manual_test_payload():
    """本地 TEST_PUSH 优先；不混用两份配置的卡片字段，不输出卡片明文。"""
    payload = dict(TEST_PUSH)
    fields = ('card_no', 'cvv', 'expired_at')
    if any(field in payload for field in fields):
        if not all(isinstance(payload.get(field), str) and payload[field].strip() for field in fields):
            raise TestCardDataError('TEST_PUSH 中卡号、CVV、有效期必须一起填写为非空字符串')
    else:
        # 兼容移除全部卡片字段后使用旧的本机加密存储。
        payload.update(load_test_card_data())
    return payload


def ensure_environment_available(environment_id, database=None):
    """只读核查现有审批任务，避免手动测试已被队列占用的环境。"""
    database = Path(database) if database is not None else PROJECT_ROOT / "work/webhook/messages.sqlite3"
    if not database.is_file():
        raise BillingLocationReview("无法核查现有审批队列，停止启动测试")
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            for row in db.execute("SELECT payload FROM approval_tasks WHERE status IN ('pending','processing')"):
                task = json.loads(row[0])
                ids = task.get("environment_ids", [task.get("environment_id")])
                if not isinstance(ids, list):
                    raise ValueError()
                if environment_id in ids:
                    raise BillingLocationReview("该环境有待执行或执行中的审批任务，停止启动绑卡测试")
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        raise BillingLocationReview("审批队列核查失败，停止启动绑卡测试") from None


def main(argv=None):
    try:
        log_path = enable_file_logging()
    except OSError:
        print("无法创建独立测试日志，尚未启动浏览器流程。", flush=True)
        return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timezone", help="可选：指定与推送偏移一致的页面完整时区名称，默认不限城市")
    parser.add_argument("--environment-id", help="可明确本次测试环境；默认从 environment_ids 读取")
    # 兼容之前给出的启动命令；旧模式参数不再强制选择页面分支。
    parser.add_argument("--flow", choices=("auto", "second"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    print(f"开始自动识别入口测试；日志：{log_path}；根据页面判断流程，填写复核后提交；换卡继续设置默认卡、关闭成功提示 Done 并核查 Default。", flush=True)
    if args.flow == "second":
        print("旧 --flow second 参数已忽略，本次仍由页面自动判断流程。", flush=True)
    try:
        args.environment_id = binding_environment_id(TEST_PUSH, args.environment_id)
        print("正在核查本次测试环境是否被审批队列占用。", flush=True)
        ensure_environment_available(args.environment_id)
        print("环境占用核查通过。", flush=True)
    except BillingLocationReview as exc:
        print(str(exc), flush=True)
        return 1
    try:
        print("正在读取本机测试配置。", flush=True)
        payload = load_manual_test_payload()
        print("本机测试配置读取完成。", flush=True)
    except TestCardDataError as exc:
        print(str(exc), flush=True)
        return 1
    try:
        parameters = push_to_binding_parameters(payload, timezone_name=args.timezone)
        build_billing_url(parameters)
        location_targets(parameters)
        business_info_targets(parameters)
        card_details_targets(parameters, require_name=False)
        ensure_environment_available(args.environment_id)
        print("测试参数及环境复核通过，准备连接浏览器。", flush=True)
    except (ValueError, BillingLocationReview) as exc:
        print(str(exc), flush=True)
        return 1
    # 避免连接库的调试日志包含请求或页面输入数据。
    logging.disable(logging.CRITICAL)
    try:
        result = open_billing_pages(args.environment_id, "1", parameters, action="bind-flow",
                                    save_card=True, entry_mode="auto")
        print(f"本次测试已结束；退出码={result}；环境和页面已保留。", flush=True)
        return result
    except Exception as exc:
        print(f"浏览器测试未完成：{type(exc).__name__}；请检查环境和保留页面。", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
