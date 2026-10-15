"""审批结果独立回传，不执行浏览器业务。"""
import os
import requests
from shared.runtime import LOGGER, LOG_TASK_ID

REPORT_URL = "https://business.wewallmedia.com/api/busine_invites/approve"
HEADERS = {
    "X-Access-Key": os.getenv("X_ACCESS_KEY", ""),
    "Accept-Language": "zh_CN",
    "Accept": "application/json",
}
if os.getenv("ACCESS_TOKEN"):
    HEADERS["Authorization"] = os.environ["ACCESS_TOKEN"]

def normalize_task_id(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("任务缺少有效的整数 id，无法回传结果")
    text = str(value).strip()
    if not text.isascii() or not text.isdecimal() or int(text) <= 0:
        raise ValueError(f"任务 id 无效: {value!r}")
    return int(text)

def report_result(task_id, status, remark):
    """提交 multipart/form-data；仅按 HTTP 200 确认送达，不解析响应正文。"""
    if status not in ("1", "2"):
        raise ValueError("回传 status 只能为字符串 1 或 2")
    response = requests.post(
        REPORT_URL,
        headers=HEADERS,
        files={
            "id": (None, str(normalize_task_id(task_id))),
            "status": (None, status),
            "remark": (None, "" if status == "1" else remark),
        },
        timeout=(10, 30),
        allow_redirects=False,
    )
    LOGGER.info(f'任务 {task_id} 回传 HTTP 状态码: {response.status_code}')
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"回传接口返回非成功状态 {response.status_code}")

def deliver_result(identifier, status, remark):
    task_token = LOG_TASK_ID.set(str(identifier))
    try:
        report_result(identifier, status, remark)
    finally:
        LOG_TASK_ID.reset(task_token)
