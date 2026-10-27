"""Dedicated .201 ID queue. All browser work requires a central lease and explicit queue start."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

import requests
from playwright.sync_api import sync_playwright

from account_creation.ad_account_id import collect, load_result
from account_creation.profile_remark import AdsPowerRemarkClient
from account_creation.profile_remark import ProfileRemarkReviewRequired
from account_creation.login_recovery import credentials_from_remark,restore_login
from account_creation.api_diagnostics import ApiDiagnostic
from shared.environment_lock import environment_lock
from task_queue.account_secrets import AccountCipher
from task_queue.ad_id_backfill import close_owned
from task_queue.pipeline_files import atomic_bytes
from task_queue.pipeline_cleanup import cleanup_requested

MAX_WINDOWS = 3

class AdPipelineNode:
    def __init__(self,config):
        if config.get('node_id')!='node201':
            raise ValueError('Wrong ID node identity')
        self.config=config;self.root=Path(config['data_directory']);self.root.mkdir(parents=True,exist_ok=True)
        self.cipher=AccountCipher();self.stop=threading.Event()
        self.pool=ThreadPoolExecutor(max_workers=MAX_WINDOWS,thread_name_prefix='ad-collection')
        self.running={};self.wake=threading.Event()
        self.session=requests.Session();self.session.trust_env=False
        key=Path(config['api_key_file']).read_text(encoding='utf-8-sig').strip()
        if not key or '\n' in key or '\r' in key:
            raise ValueError('Invalid AdsPower key file')
        os.environ['ADSPOWER_API_KEY']=key
        self.client=AdsPowerRemarkClient(config.get('base_url','http://127.0.0.1:50325'))

    def call(self,path,data):
        token=Path(self.config['node_token_file']).read_text(encoding='utf-8-sig').strip()
        response=self.session.post(self.config['coordinator'].rstrip('/')+path,json=data,
            headers={'Authorization':'Bearer '+token},verify=self.config['tls_certificate'],timeout=(5,30),allow_redirects=False)
        if response.status_code!=200:
            raise RuntimeError('ID coordinator request not accepted')
        return response.json()

    def flush(self):
        for path in (self.root/'outbox').glob('*.dpapi'):
            data=self.cipher.open(path.read_bytes(),path.stem)
            if self.call('/ad-worker/result',data).get('accepted') is not True:
                raise RuntimeError('ID result not acknowledged')
            path.unlink()
            journal=self.root/'jobs'/path.name
            if journal.exists():
                atomic_bytes(self.root/'completed'/path.name,journal.read_bytes());journal.unlink()

    def confirmed_inactive(self, environment):
        """Observe closure after our open attempt; never send another stop request."""
        try:
            return self.client._remark_request('GET','/api/v1/browser/active',
                params={'user_id':environment}).get('status') == 'Inactive'
        except Exception:
            return False

    def read_remark(self,environment):
        # Only safe reads may retry transient transport/API throttling failures.
        for attempt in range(3):
            try:return self.client.get_remark(environment)
            except ProfileRemarkReviewRequired as error:
                transient=error.diagnostic.reason in {'connection','transport','timeout','rate_limited','gate_timeout'}
                if not transient or attempt==2:raise
                time.sleep(attempt+1)

    def execute(self,payload):
        job=payload['job'];job_id=job['job_id'];environment=job['environment'];lease=payload['lease_id']
        if (job.get('registered') is not True and job.get('allow_login_probe') is not True
                or not re.fullmatch(r'ad-account-[a-f0-9]{64}',job_id)):
            raise ValueError('ID task lacks original-account proof')
        claim={'job_id':job_id,'environment':environment,'lease_id':lease}
        if self.call('/ad-worker/lease',claim).get('owned') is not True:
            raise RuntimeError('ID lease not owned')
        result={**claim,'outcome':'review','window_closed':None,'account_id':'','reason':'read_not_confirmed'}
        journal=self.root/'jobs'/(job_id+'.dpapi')
        atomic_bytes(journal,self.cipher.seal(payload,job_id))
        opened=False;open_requested=False;evidence=False;confirmed_inactive=False
        stage='environment_identity';diagnostic={}
        with environment_lock(environment,self.config['environment_lock_directory']):
            try:
                from task_queue.sheet_accounts import email_key
                remark=self.read_remark(environment)
                if email_key(remark.split('|',1)[0])!=email_key(job['email']):
                    raise ValueError('Original environment email differs')
                stage='initial_window_status'
                active=self.client._remark_request('GET','/api/v1/browser/active',params={'user_id':environment})
                if active.get('status')!='Inactive':
                    raise RuntimeError('Original environment not confirmed closed')
                confirmed_inactive=True
                stage='lease_check'
                if self.call('/ad-worker/lease',claim).get('owned') is not True:
                    raise RuntimeError('ID lease no longer owned')
                collected=Path(self.config.get('collected_directory',self.root/'collected'))
                stage='cached_result'
                previous=load_result(environment,email=job['email'],directory=collected)
                if previous and previous.status=='verified':
                    result.update(outcome='verified',account_id=previous.account_id,reason='')
                    return  # finally saves the outbox; cached IDs do not reopen browsers.
                stage='open_environment';open_requested=True
                endpoint=self.client.start_environment(environment);opened=True
                stage='browser_connection'
                with sync_playwright() as driver:
                    browser=driver.chromium.connect_over_cdp(endpoint,timeout=30000)
                    if len(browser.contexts)!=1:
                        raise RuntimeError('Original browser context not unique')
                    stage='collect_ad_id'
                    def login(page):
                        credentials=credentials_from_remark(remark,job['email'],
                            two_factor_enabled=job.get('two_factor_enabled') is True,allow_challenge_key=True)
                        return restore_login(page,browser.contexts[0],environment,credentials.email,
                            credentials.password,job['account_name'],directory=self.root/'login-recovery',
                            attempt_id=lease,key_provider=lambda:credentials.key,
                            check_lease=lambda:self.call('/ad-worker/lease',claim).get('owned') is True,
                            require_profile=False)
                    ad=collect(browser.contexts[0],environment,job['email'],directory=collected,
                               retry=True,restore_login=login)
                    result.update(outcome='verified' if ad.status=='verified' else 'unavailable',
                                  account_id=ad.account_id,reason=ad.reason)
                stage='save_evidence'
                atomic_bytes(self.root/'evidence'/(job_id+'.json'),
                    json.dumps({'status':result['outcome'],'reason':ad.reason}).encode())
                evidence=True
            except Exception as error:
                # Store fixed stages and exception class only, never messages containing credentials or URLs.
                error_type=type(error).__name__
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',error_type):
                    error_type='Exception'
                diagnostic={'stage':stage,'error_type':error_type}
                result['reason']=stage+':'+error_type
                detail=getattr(error,'diagnostic',None)
                if isinstance(detail,ApiDiagnostic):
                    diagnostic['api_diagnostic']=json.loads(detail.encode())
                    result['api_diagnostic']=detail.encode()
                hints=getattr(error,'startup_hints',None)
                if isinstance(hints,list):
                    allowed={'kernel','download','permission','already_open','parameters','synchronization','not_found','upgrade','network','login'}
                    result['startup_hints']=[h for h in hints if isinstance(h,str) and h in allowed]
                    diagnostic['startup_hints']=result['startup_hints']
                try:
                    atomic_bytes(self.root/'evidence'/(job_id+'.json'),
                        json.dumps({'status':'needs_review',**diagnostic}).encode())
                    evidence=True
                except OSError:
                    pass
            finally:
                if opened and evidence:
                    try:
                        close_owned(self.client,environment);result['window_closed']=True
                    except Exception as error:
                        error_type=type(error).__name__
                        diagnostic['close_error_type']=(error_type if re.fullmatch(
                            r'[A-Za-z_][A-Za-z0-9_]{0,63}',error_type) else 'Exception')
                        result['window_closed']=False
                if (open_requested or stage=='environment_identity') and result['window_closed'] is not True:
                    # start/stop can fail after AdsPower has already closed the window.
                    # A remark failure before any open also needs only a status query.
                    # A read-only confirmation resolves this without a repeated stop or business attempt.
                    result['window_closed']=self.confirmed_inactive(environment)
                if not open_requested and confirmed_inactive:
                    # This worker never attempted to open; it cannot own or close a pre-existing window.
                    result['window_closed']=True
                if result['window_closed'] is not True:
                    marker=hashlib.sha256(environment.encode()).hexdigest()+'.json'
                    atomic_bytes(self.root/'blocked-windows'/marker,
                        json.dumps({'closed':False,'slot':payload.get('slot',0)}).encode())
                if diagnostic:
                    try:
                        atomic_bytes(self.root/'evidence'/(job_id+'.json'),json.dumps({
                            'status':'needs_review' if result['outcome']=='review' else result['outcome'],
                            'window_closed':result['window_closed'],**diagnostic}).encode())
                    except OSError:
                        pass
                atomic_bytes(self.root/'outbox'/(job_id+'.dpapi'),self.cipher.seal(result,job_id))

    def run_payload(self,payload):
        # Playwright and HTTP sessions belong to this task thread, never shared across windows.
        worker=AdPipelineNode(self.config)
        try:
            worker.execute(payload)
        finally:
            worker.session.close();worker.pool.shutdown(wait=True)

    def occupied_slots(self):
        occupied=set(self.running)
        for path in (self.root/'jobs').glob('*.dpapi'):
            payload=self.cipher.open(path.read_bytes(),path.stem)
            occupied.add(payload.get('slot',0))
        for path in (self.root/'blocked-windows').glob('*.json'):
            occupied.add(json.loads(path.read_text(encoding='utf-8')).get('slot',0))
        if any(type(slot) is not int or not 0<=slot<MAX_WINDOWS for slot in occupied):
            raise ValueError('Unresolved ID window slot')
        return occupied

    def tick(self):
        if not self.config.get('integration_ready'):
            return
        self.flush()
        cleanup_requested(self.call,self.client,'/ad-worker',self.root,close=close_owned)
        for slot,future in list(self.running.items()):
            if future.done():
                del self.running[slot]
                try:
                    future.result()
                except Exception:
                    print('ID任务保留原租约与记录，等待核查',flush=True)
        self.call('/ad-worker/heartbeat',{'ready':True,'blocked':bool(list((self.root/'blocked-windows').glob('*.json')))})
        if not self.config.get('execution_enabled'):
            return
        occupied=self.occupied_slots();worked=False
        for slot in range(MAX_WINDOWS):
            if slot in occupied:
                continue
            payload=self.call('/ad-worker/claim',{'slot':slot}).get('task')
            if payload:
                if payload.get('slot')!=slot:
                    raise ValueError('ID coordinator window protocol differs')
                future=self.pool.submit(self.run_payload,payload)
                self.running[slot]=future
                future.add_done_callback(lambda _:self.wake.set())
                worked=True
        return worked

    def loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            worked=False
            try:
                worked=self.tick()
            except Exception:
                print('ID队列等待连接、原环境或人工核查；没有重新执行创建',flush=True)
            self.wake.wait(0 if worked else 5)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True)
    args=parser.parse_args();config=json.loads(args.config.read_text(encoding='utf-8-sig'))
    AdPipelineNode(config).loop()


if __name__=='__main__':
    main()
