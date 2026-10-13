"""仅保存指定关联字段和最终回传，不包含卡片数据或网络发送。"""
import json
import time

RETURN_FIELDS = ('type', 'account_id', 'account_demand_id', 'card_id', 'account_card_id')


def return_fields(data):
    return {key: data[key] for key in RETURN_FIELDS if key in data}


def initialize_outbox(db):
    db.execute('''CREATE TABLE IF NOT EXISTS billing_result_outbox (
        receipt_id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
        payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'awaiting_endpoint',
        created_at REAL NOT NULL)''')
    columns = {row[1] for row in db.execute('PRAGMA table_info(billing_result_outbox)')}
    for name, definition in (
            ('attempts', 'INTEGER NOT NULL DEFAULT 0'),
            ('next_attempt_at', 'REAL NOT NULL DEFAULT 0'),
            ('locked_until', 'REAL NOT NULL DEFAULT 0'),
            ('claim_token', 'TEXT'), ('last_error', 'TEXT'), ('delivered_at', 'REAL')):
        if name not in columns:
            db.execute(f'ALTER TABLE billing_result_outbox ADD COLUMN {name} {definition}')


def result_payload(fields, result):
    status = result.get('status')
    if status in ('binding_verified', 'default_verified'):
        code, message = 200, '成功'
    elif status == 'not_matched':
        code, message = 404, '未找到唯一匹配的目标卡片'
    elif status == 'failed':
        code, message = 500, '所有候选环境均无法连接或加载目标页面'
    else:
        code = 409
        message = {
            'execution_interrupted': '执行中断，结果未确认，需要人工核查；请勿重复提交',
            'workflow_unconfirmed': '最终绑卡或默认卡状态未确认，需要人工核查',
            'execution_unconfirmed': '业务执行结果未确认，需要人工核查',
            'default_done_unconfirmed': '默认卡完成提示未确认，需要人工核查',
            'default_confirmation_unconfirmed': '默认卡确认结果未确认，需要人工核查',
            'default_menu_unconfirmed': '默认卡操作结果未确认，需要人工核查',
            'card_menu_unconfirmed': '目标卡片操作结果未确认，需要人工核查',
            'default_state_unconfirmed': '最终默认卡状态未确认，需要人工核查',
            'default_done_step_interrupted': '默认卡完成阶段中断，需要人工核查',
            'default_confirmation_step_interrupted': '默认卡确认阶段中断，需要人工核查',
            'default_menu_step_interrupted': '默认卡操作阶段中断，需要人工核查',
            'menu_step_interrupted': '目标卡片操作阶段中断，需要人工核查',
        }.get(result.get('reason'), '业务未完成最终核查，需要人工核查')
    return dict(code=code, **return_fields(fields), msg=message)


def save_outcome(db, receipt, request_id, fields, result):
    # 与任务终态在同一事务落盘；缺少回传 URL 时不猜测、不发送、不重跑业务。
    db.execute('INSERT OR IGNORE INTO billing_result_outbox '
               '(receipt_id,request_id,payload,created_at) VALUES (?,?,?,?)',
               (receipt, request_id, json.dumps(result_payload(fields, result),
                ensure_ascii=False, allow_nan=False), time.time()))
