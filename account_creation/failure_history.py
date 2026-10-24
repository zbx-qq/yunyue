"""每次失败保留固定诊断，成功不清除历史；不保存异常原文或页面数据。"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path

from account_creation.api_diagnostics import ApiDiagnostic


def record_failure(database, environment, row, outcome, diagnostic):
    if not isinstance(environment, str) or not environment:
        return
    checked = ApiDiagnostic.decode(diagnostic)
    if type(row) is not int or outcome not in {'failed', 'review', 'close_pending'}:
        raise ValueError('失败历史字段无效')
    root = Path(database).parent / 'failures'
    root.mkdir(parents=True, exist_ok=True)
    path = root / (hashlib.sha256(environment.encode()).hexdigest() + '.jsonl')
    payload = {'time': datetime.now(timezone.utc).isoformat(), 'row': row,
               'outcome': outcome, 'diagnostic': json.loads(checked.encode())}
    # 调用方持有原账号锁；一次追加并同步，后续成功不覆盖先前事件。
    with path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n')
        handle.flush()
        os.fsync(handle.fileno())
