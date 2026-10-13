"""绑卡 API 的业务结构校验，错误不包含输入值。"""
from billing.binding import build_billing_url
from billing.push_payload import push_to_binding_parameters, push_environment_ids, PUSH_FIELD_MAP
from billing.location import location_targets
from billing.business_info import business_info_targets
from billing.card_details import card_details_targets
from billing.result_protocol import RETURN_FIELDS, return_fields


def binding_parameters(data):
    if isinstance(data, dict) and (data.get('timezone') is None or
            isinstance(data.get('timezone'), str) and not data['timezone'].strip()):
        raise ValueError('timezone 不能为空')
    try:
        if not isinstance(data, dict) or set(data) - (set(PUSH_FIELD_MAP.values()) |
                set(RETURN_FIELDS) | {'code', 'bm_code', 'environment_ids', 'id', 'business_street2'}):
            raise ValueError()
        for field in ('code', 'bm_code'):
            value = data.get(field)
            if not isinstance(value, str) or not 1 <= len(value) <= 32 \
                    or not value.isascii() or not value.isdecimal() or int(value) <= 0:
                raise ValueError()
        for field in ('currency_name', 'business_country_code'):
            if field in data and not isinstance(data[field], str):
                raise ValueError()
        parameters = push_to_binding_parameters(data)
        parameters['environment_ids'] = push_environment_ids(data)
        build_billing_url(parameters)
        location_targets(parameters)
        business_info_targets(parameters)
        card = card_details_targets(parameters, require_name=False)
        parameters.update(card_number=card['card_number'], expiry=card['expiry'], cvv=card['cvv'])
        fields = return_fields(data)
        if fields:
            parameters['return_fields'] = fields
        if 'id' in data:
            value = data['id']
            if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).isascii() \
                    or not str(value).isdecimal() or not 1 <= len(str(value)) <= 32 or int(value) <= 0:
                raise ValueError()
            parameters['task_id'] = str(value)
        return parameters
    except Exception:
        raise ValueError('绑卡业务字段缺失、格式无效或包含未知字段') from None
