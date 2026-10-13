"""供调用方参考的业务结构；HTTP 请求必须先加密整个 PushEnvelope。"""
from typing import Generic, Literal, NotRequired, TypeVar, TypedDict

T = TypeVar('T')


class BindingData(TypedDict):
    code: str
    bm_code: str
    environment_ids: list[str]
    timezone: str
    card_no: str
    cvv: str
    expired_at: str
    business_street: str
    business_city: str
    business_state: str
    business_zip: str
    id: NotRequired[str | int]
    currency_name: NotRequired[str]
    business_country_code: NotRequired[str]
    business_street2: NotRequired[str]
    type: NotRequired[object]
    account_id: NotRequired[object]
    account_demand_id: NotRequired[object]
    card_id: NotRequired[object]
    account_card_id: NotRequired[object]


class DefaultCardData(TypedDict):
    code: str
    bm_code: str
    environment_ids: list[str]
    id: NotRequired[str | int]
    card_last4: NotRequired[str]
    card_no: NotRequired[str]
    last4: NotRequired[str]
    card_type: NotRequired[str]
    type: NotRequired[object]
    account_id: NotRequired[object]
    card_id: NotRequired[object]
    account_card_id: NotRequired[object]
    account_demand_id: NotRequired[object]
    # card_last4 和 card_no 至少提供一项；同时提供时末四位必须相同。


class PushEnvelope(TypedDict, Generic[T]):
    request_id: str
    data: T
    event: NotRequired[str]
    sent_at: NotRequired[str]


class EncryptedRequest(TypedDict):
    data: str


class AcceptedResponse(TypedDict):
    success: Literal[True]
    code: Literal['accepted']
    message: str
    receipt_id: str
    request_id: str
    duplicate: bool
    status: str
    result_url: str


class BindingResult(TypedDict):
    status: Literal['binding_verified', 'needs_review', 'failed']
    reason: NotRequired[str]
    flow: NotRequired[Literal['first', 'second']]
    card_verified: NotRequired[bool]
    default_confirmed: NotRequired[bool]


class BindingResultResponse(TypedDict):
    success: Literal[True]
    code: Literal['binding_result']
    receipt_id: str
    request_id: str
    status: Literal['pending', 'processing', 'binding_verified', 'needs_review', 'failed']
    stage: str
    result: BindingResult | None


class DefaultResult(TypedDict):
    status: str
    matched: bool | None
    reason: NotRequired[str]
    matching_card_count: NotRequired[int]
    environment_id: NotRequired[str]
    default_confirmed: NotRequired[bool]
    target_is_default: NotRequired[bool]
    default_count: NotRequired[int]
    other_default_count: NotRequired[int]
    menu_click_attempted: NotRequired[bool]
    menu_clicked: NotRequired[bool]
    menu_opened: NotRequired[bool]
    default_click_attempted: NotRequired[bool]
    default_menu_clicked: NotRequired[bool]
    confirmation_ready: NotRequired[bool]
    confirmation_click_attempted: NotRequired[bool]
    confirmation_clicked: NotRequired[bool]
    default_success_ready: NotRequired[bool]
    done_click_attempted: NotRequired[bool]
    done_clicked: NotRequired[bool]
    success_closed: NotRequired[bool]


class DefaultResultResponse(TypedDict):
    success: Literal[True]
    code: Literal['check_result']
    receipt_id: str
    request_id: str
    status: str
    result: DefaultResult | None


class ErrorResponse(TypedDict):
    success: Literal[False]
    code: str
    message: str
    msg: NotRequired[str]


class FinalPushResult(TypedDict):
    code: int
    msg: str
    type: NotRequired[object]
    account_id: NotRequired[object]
    account_demand_id: NotRequired[object]
    card_id: NotRequired[object]
    account_card_id: NotRequired[object]
