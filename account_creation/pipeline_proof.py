"""Read-only, identity-bound source evidence for the three account queues."""
import hashlib
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from datetime import date

from account_creation.ad_account_id import load_result
from account_creation.workflow_state import WorkflowState, STEPS
from shared.paths import PROJECT_ROOT


def read_proof(item, database, *, root=PROJECT_ROOT):
    environment, email, name = item['environment'], item['email'].strip().casefold(), item['name']
    first, last = name.split()
    identity = hashlib.sha256((email + '\0' + first + '\0' + last).encode()).hexdigest()
    account = hashlib.sha256(email.encode()).hexdigest()
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        record = db.execute('SELECT * FROM tasks WHERE account=? AND environment=?', (account, environment)).fetchone()
    if record is None:
        raise ValueError('Original environment not bound to account')
    registration = Path(root) / 'work/account_creation/registration' / (hashlib.sha256(environment.encode()).hexdigest()+'.json')
    data = json.loads(registration.read_text(encoding='utf-8'))
    if (data.get('version')!=1 or data.get('status') not in {'prepared','submitting','submitted_needs_review','profile_home_opened'}
            or data['identity'] != identity):
        raise ValueError('Original registration identity differs')
    date.fromisoformat(data['birthday'])
    path = Path(root) / 'work/account_creation/workflows'
    state = WorkflowState(environment, identity, directory=path)
    if not state.existed:
        return {'registered': data['status']=='profile_home_opened','registration_status':data['status'],
                'two_factor_enabled':False,'personal_complete': False, 'page': {},
                'source_closed': record['close_state']=='closed','identity':identity}
    steps = state.record['steps']
    registered = data['status'] == 'profile_home_opened'
    complete = registered and all(steps.get(step) == 'done' or step == 'password' and steps.get(step) == 'skipped'
                                  for step in STEPS)
    ad = load_result(environment, email=email, directory=Path(root)/'work/account_creation/ad_account_ids')
    return {'registered': registered,'registration_status':data['status'],
            'two_factor_enabled':steps.get('done')=='done','personal_complete': complete,
            'source_closed': record['close_state'] == 'closed',
            'personal_completed_on': state.record.get('personal_completed_on') or state.record.get('completed_on'),
            'page': state.record['page_creation'],
            'ad_account_id': ad.account_id if ad and ad.status == 'verified' else '',
            'identity': identity}
