"""任务 ID 和环境列表的公共格式约定。"""
from shared.errors import TaskValidationError

def task_id(value):
    if isinstance(value, bool) or value is None:
        raise TaskValidationError("任务 id 必须为正整数")
    text = str(value).strip()
    if len(text) > 19 or not text.isascii() or not text.isdecimal() or not 0 < int(text) <= 9223372036854775807:
        raise TaskValidationError("任务 id 必须为 SQLite 可保存的正整数")
    return int(text)

def task_environment_ids(raw):
    """新格式按数组顺序尝试；兼容旧任务中的单个环境。"""
    if "environment_ids" in raw:
        if "environment_id" in raw:
            raise TaskValidationError("environment_ids 和 environment_id 不能同时提供")
        values = raw["environment_ids"]
        if not isinstance(values, list) or not values:
            raise TaskValidationError("environment_ids 必须是非空环境 ID 数组")
        if len(values) > 100:
            raise TaskValidationError("每条任务最多提供 100 个 environment_ids")
    else:
        values = [raw.get("environment_id")]
    result = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            field = "environment_ids 中每个环境 ID" if "environment_ids" in raw else "environment_id"
            raise TaskValidationError(f"{field}必须是非空字符串")
        environment = value.strip()
        if environment not in result:
            result.append(environment)
    return result
