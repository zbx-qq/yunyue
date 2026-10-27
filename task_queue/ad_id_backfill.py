"""Standalone historical ad-ID reader. Own journal; original task state is read-only."""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from playwright.sync_api import sync_playwright

from account_creation.ad_account_id import collect
from account_creation.profile_remark import AdsPowerRemarkClient
from shared.environment_lock import environment_lock
from task_queue.account_secrets import AccountCipher
from task_queue.sheet_accounts import SheetClient, SheetError, email_key, serial_number


class BackfillError(RuntimeError):
    pass


def task_key(source, email):
    return 'account-' + hashlib.sha256((source + '\0' + email_key(email)).encode()).hexdigest()


def profiles(client):
    result, environments, page = {}, set(), 1
    while True:
        data = client._remark_request('GET', '/api/v1/user/list', params={'page': page, 'page_size': 100})
        rows = data.get('list') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise BackfillError('AdsPower list unavailable')
        for row in rows:
            number, environment = str(row.get('serial_number', '')), row.get('user_id')
            serial_number(number)
            if not isinstance(environment, str) or not environment or number in result or environment in environments:
                raise BackfillError('AdsPower binding is not unique')
            result[number] = row
            environments.add(environment)
        if len(rows) < 100:
            return result
        page += 1
        if page > 1000:
            raise BackfillError('AdsPower pagination limit')


def select_candidates(rows, available, source):
    selected, skipped = [], Counter()
    by_email = {}
    for serial, profile in available.items():
        try:
            email = email_key(str(profile.get('remark', '')).split('|', 1)[0])
        except SheetError:
            continue
        by_email.setdefault(email, []).append((serial, profile))
    for row in rows:
        if str(row.get('ad_account_id', '')).strip():
            skipped['already_has_id'] += 1
            continue
        try:
            email = email_key(row['email'])
        except (SheetError, KeyError):
            skipped['invalid_email'] += 1
            continue
        task = task_key(source, email)
        matches = by_email.get(email, [])
        if not matches:
            skipped['environment_not_visible'] += 1
            continue
        if len(matches) != 1:
            skipped['environment_not_unique'] += 1
            continue
        serial, profile = matches[0]
        environment = profile['user_id']
        selected.append({'task': task, 'email': email, 'serial': serial,
                         'sheet_serial': str(row.get('adsPowerId', '')).strip(),
                         'environment': environment, 'row': row['rowNumber']})
    return selected, skipped


class Journal:
    def __init__(self, path, *, cipher=None):
        self.path, self.cipher = Path(path), cipher or AccountCipher()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS results(task TEXT PRIMARY KEY,payload BLOB NOT NULL,
                status TEXT NOT NULL,account_id TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '',
                closed INTEGER NOT NULL DEFAULT 1,updated REAL NOT NULL)''')
            # Interrupted reads are never silently repeated, nor are unknown windows stopped.
            db.execute("UPDATE results SET status='unavailable',reason='interrupted_read' WHERE status='running'")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, entry):
        with self.db() as db:
            old = db.execute('SELECT payload FROM results WHERE task=?', (entry['task'],)).fetchone()
            if old:
                previous = self.cipher.open(old['payload'], entry['task'])
                if any(previous[k] != entry[k] for k in ('email', 'serial', 'environment')):
                    raise BackfillError('Backfill identity changed')
            else:
                db.execute('INSERT INTO results(task,payload,status,updated) VALUES (?,?,?,?)',
                           (entry['task'], self.cipher.seal(entry, entry['task']), 'pending', time.time()))

    def update(self, task, **values):
        if not set(values) <= {'status', 'account_id', 'reason', 'closed'}:
            raise ValueError('Invalid journal update')
        with self.db() as db:
            db.execute('UPDATE results SET ' + ','.join(k + '=?' for k in values) + ',updated=? WHERE task=?',
                       (*values.values(), time.time(), task))

    def rows(self, status):
        with self.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM results WHERE status=? ORDER BY rowid', (status,))]

    def counts(self):
        with self.db() as db:
            return dict(db.execute('SELECT status,count(*) FROM results GROUP BY status'))


def close_owned(client, environment):
    data = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': environment})
    if data.get('status') == 'Inactive':
        return
    if data.get('status') != 'Active':
        raise BackfillError('Browser status unknown')
    client._remark_request('GET', '/api/v1/browser/stop', params={'user_id': environment})
    for _ in range(6):
        data = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': environment})
        if data.get('status') == 'Inactive':
            return
        time.sleep(1)
    raise BackfillError('Browser close not confirmed')


def deliver(journal, sheet):
    for row in journal.rows('verified'):
        entry = journal.cipher.open(row['payload'], row['task'])
        try:
            sheet.write_ad_account_id(entry['email'], row['account_id'], entry.get('sheet_serial', entry['serial']))
        except Exception:
            journal.update(row['task'], reason='writeback_pending')
        else:
            journal.update(row['task'], status='delivered', reason='')


def run(config, *, execute=False, limit=0, deliver_only=False):
    if execute and config.get('pipeline_managed') is True and not deliver_only:
        raise BackfillError('此机器已接入统一采集队列，请在统一页面启动广告ID队列，勿运行旧独立执行入口')
    if execute and config.get('execution_enabled') is not True:
        raise BackfillError('Execution disabled; explicit configuration and user authorization required')
    directory = Path(config['data_directory'])
    sheet = SheetClient(**config['google'])
    key = Path(config['api_key_file']).read_text(encoding='utf-8-sig').strip()
    client = AdsPowerRemarkClient(config['base_url'], api_key=key)
    with environment_lock('ad-id-backfill-coordinator', directory / 'locks'):
        if deliver_only:
            journal = Journal(directory / 'progress.sqlite3')
            deliver(journal, sheet)
            print(json.dumps({'counts': journal.counts(), 'mode': 'delivery_only'}), flush=True)
            return
        journal = Journal(directory / 'progress.sqlite3') if execute else None
        pending = journal.rows('pending') if journal is not None else []
        if pending:
            source_rows, entries = [], []
            print(json.dumps({'stage': 'resume_pending', 'pending': len(pending)}), flush=True)
        else:
            print(json.dumps({'stage': 'read_sheet'}), flush=True)
            source_rows = sheet.read_rows()
            print(json.dumps({'stage': 'read_environments'}), flush=True)
            entries, skipped = select_candidates(source_rows, profiles(client), sheet.source)
            print(json.dumps({'candidates': len(entries), 'skipped': skipped, 'execute': execute}), flush=True)
        if not execute:
            return
        for entry in entries:
            journal.add(entry)
        writeback = config.get('writeback_enabled', True)
        if writeback:
            deliver(journal, sheet)
        with journal.db() as db:
            interrupted = [dict(row) for row in db.execute('SELECT * FROM results WHERE closed=0')]
        for row in interrupted:
            entry = journal.cipher.open(row['payload'], row['task'])
            try:
                with environment_lock(entry['environment'], config['environment_lock_directory']):
                    active = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': entry['environment']})
                    if active.get('status') == 'Inactive':
                        journal.update(row['task'], closed=1)
            except Exception:
                pass
        with journal.db() as db:
            unclosed = db.execute('SELECT count(*) FROM results WHERE closed=0').fetchone()[0]
        if unclosed:
            print(json.dumps({'status': 'needs_review', 'unconfirmed_windows': unclosed}), flush=True)
            return
        count = 0
        for row in journal.rows('pending'):
            if (directory / 'stop').exists() or limit and count >= limit:
                break
            entry = journal.cipher.open(row['payload'], row['task'])
            # Re-read the source row immediately before opening. A filled ID needs no browser.
            current = (sheet.read_account(entry['email']) if writeback or not source_rows else
                       next((r for r in source_rows if email_key(r['email']) == entry['email']), None))
            if not current or str(current.get('adsPowerId', '')).strip() != entry.get('sheet_serial', entry['serial']):
                journal.update(row['task'], status='unavailable', reason='source_binding_changed')
                continue
            if current.get('ad_account_id'):
                journal.update(row['task'], status='skipped', reason='already_has_id')
                continue
            stage = 'environment_check'
            try:
                with environment_lock(entry['environment'], config['environment_lock_directory']):
                    # Check exact environment metadata again; never adopt an already-open window.
                    if email_key(client.get_remark(entry['environment']).split('|', 1)[0]) != entry['email']:
                        raise BackfillError('Environment binding changed')
                    active = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': entry['environment']})
                    if active.get('status') != 'Inactive':
                        journal.update(row['task'], reason='environment_busy')
                        continue
                    journal.update(row['task'], status='running', closed=0, reason='')
                    count += 1
                    stage = 'browser_start'
                    endpoint = client.start_environment(entry['environment'])
                    stage = 'browser_connect'
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
                        stage = 'browser_context'
                        if len(browser.contexts) != 1:
                            raise BackfillError('Browser context not unique')
                        stage = 'collect'
                        result = collect(browser.contexts[0], entry['environment'], entry['email'],
                                         directory=directory / 'collected')
                    journal.update(row['task'], status=result.status if result.status == 'verified' else 'unavailable',
                                   account_id=result.account_id, reason=result.reason or ('interrupted_read' if result.status == 'reading' else ''))
                    stage = 'browser_close'
                    close_owned(client, entry['environment'])
                    journal.update(row['task'], closed=1)
            except Exception as error:
                # A start/close timeout cannot authorize a second start/stop. Preserve evidence.
                diagnostic = getattr(error, 'diagnostic', None)
                rejected_closed = False
                if stage == 'browser_start' and diagnostic is not None and diagnostic.reason == 'api_rejected':
                    try:
                        active = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': entry['environment']})
                        rejected_closed = active.get('status') == 'Inactive'
                    except Exception:
                        pass
                with journal.db() as db:
                    saved = db.execute('SELECT status,closed FROM results WHERE task=?', (row['task'],)).fetchone()
                if saved['status'] == 'running':
                    journal.update(row['task'], status='unavailable',
                                   reason='browser_start_rejected' if rejected_closed else stage + '_uncertain',
                                   closed=1 if rejected_closed else saved['closed'])
                elif not saved['closed']:
                    journal.update(row['task'], reason='close_not_confirmed')
                print(json.dumps({'row': entry['row'], 'status': 'needs_review', 'stage': stage,
                                  'error_type': type(error).__name__,
                                  'startup_hints': getattr(error, 'startup_hints', []),
                                  'diagnostic': diagnostic.describe() if diagnostic is not None else ''}), flush=True)
                if not saved['closed'] and not rejected_closed:
                    break
                continue
            if writeback:
                deliver(journal, sheet)
            print(json.dumps({'row': entry['row'], 'counts': journal.counts()}), flush=True)
        print(json.dumps({'counts': journal.counts()}), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--execute', action='store_true')
    mode.add_argument('--deliver-only', action='store_true', help='Deliver saved IDs without opening any environment')
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error('limit must be nonnegative')
    try:
        run(json.loads(Path(args.config).read_text(encoding='utf-8-sig')), execute=args.execute,
            limit=args.limit, deliver_only=args.deliver_only)
    except Exception as error:
        print(json.dumps({'status': 'stopped', 'reason': 'configuration_or_source_unavailable',
                          'error_type': type(error).__name__,
                          'detail': str(error) if isinstance(error, (BackfillError, SheetError)) else ''}), flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
