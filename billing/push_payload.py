"""将绑卡推送字段转换为独立浏览器流程参数，不记录输入数据。"""

from billing.location import BILLING_COUNTRY, BILLING_CURRENCY, BillingLocationReview, timezone_offset


PUSH_FIELD_MAP = {
    "country": "business_country_code", "currency": "currency_name",
    "timezone": "timezone", "street_address_1": "business_street",
    "city": "business_city", "state": "business_state", "zip_code": "business_zip",
    "card_number": "card_no", "expiry": "expired_at", "cvv": "cvv",
}


def push_environment_ids(payload):
    ids = payload.get("environment_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
        raise BillingLocationReview("environment_ids 必须为非空环境 ID 数组")
    result = []
    for value in ids:
        if not isinstance(value, str) or not value.strip() or len(value) > 128 \
                or any(ord(char) < 32 for char in value):
            raise BillingLocationReview("environment_ids 包含无效环境 ID")
        value = value.strip()
        if value in result:
            raise BillingLocationReview("environment_ids 不得重复")
        result.append(value)
    return result


def binding_environment_id(payload, override=None, fallback=None):
    """独立测试一次只操作一个环境；多环境需明确本次测试对象。"""
    ids = push_environment_ids(payload) if "environment_ids" in payload else []
    value = override
    if value is None:
        if len(ids) > 1:
            raise BillingLocationReview("独立测试有多个环境，请用 environment-id 明确本次环境")
        value = ids[0] if ids else fallback
    if not isinstance(value, str) or not value.strip() or len(value) > 128 \
            or any(ord(char) < 32 for char in value):
        raise BillingLocationReview("测试环境 ID 无效")
    return value.strip()


def push_to_binding_parameters(payload, business_id=None, timezone_name=None):
    """code 同时作为 payment_account_id 和 asset_id；姓名由浏览器读取。"""
    if not isinstance(payload, dict):
        raise BillingLocationReview("绑卡推送数据必须为 JSON 对象")
    result = {internal: payload[external] for internal, external in PUSH_FIELD_MAP.items()
              if external in payload}
    if "bm_code" in payload and "business_id" in payload \
            and str(payload["bm_code"]).strip() != str(payload["business_id"]).strip():
        raise BillingLocationReview("bm_code 与 business_id 不一致，停止执行")
    business_value = payload.get("bm_code", payload.get("business_id"))
    if business_id is not None and business_value is not None \
            and str(business_id).strip() != str(business_value).strip():
        raise BillingLocationReview("命令行业务 ID 与推送业务 ID 不一致，停止执行")
    result.update(asset_id=payload.get("code"), payment_account_id=payload.get("code"),
                  business_id=business_id if business_id is not None else business_value)
    if "environment_ids" in payload:
        result["environment_ids"] = push_environment_ids(payload)
    # 按绑卡规则固定美国和美元，不受推送的国家、币种影响。
    result.update(country=BILLING_COUNTRY, currency=BILLING_CURRENCY)
    if isinstance(result.get("state"), str):
        result["state"] = {"FL": "Florida"}.get(result["state"].strip().upper(), result["state"].strip())
    if timezone_name is not None:
        offset = timezone_offset(result.get("timezone"))
        if offset is not None and timezone_offset(timezone_name, embedded=True) != offset:
            raise BillingLocationReview("指定的完整时区名称必须包含与推送一致的 GMT/UTC 偏移")
        result["timezone"] = timezone_name
    else:
        # 偏移相同即可，不限制城市；页面流程选择第一个可用候选。
        result["timezone_offset_mode"] = True
    return result
