"""首次业务完成日；固定北京时间，不依赖 Windows 的本地时区或 tzdata。"""
import re
from datetime import date, datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))


def beijing_today():
    return datetime.now(BEIJING).date().isoformat()


def valid_completion_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
