"""Single hidden supervisor for the explicitly enabled account production service."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from shared.environment_lock import environment_lock, EnvironmentInUse
from shared.paths import PROJECT_ROOT
from task_queue.account_service import atomic_json, now


def rotate(path, maximum=25*1024*1024):
    if path.exists() and path.stat().st_size>=maximum:
        for index in range(4,0,-1):
            old=path.with_name(path.name+'.'+str(index))
            if old.exists():old.replace(path.with_name(path.name+'.'+str(index+1)))
        path.replace(path.with_name(path.name+'.1'))


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    parser.add_argument('--start-row',type=int,required=True)
    args=parser.parse_args(argv)
    directory=PROJECT_ROOT/'work/account_queue'
    directory.mkdir(parents=True,exist_ok=True)
    try:
        with environment_lock('account-production-supervisor',directory/'supervisor-locks'):
            while not (directory/'production.stop').exists():
                for name in ('worker.stdout.log','worker.stderr.log'):rotate(directory/name)
                environment=dict(os.environ,PYTHONUTF8='1',PYTHONUNBUFFERED='1')
                python=PROJECT_ROOT/'.venv-webhook/Scripts/python.exe'
                command=[str(python),'-X','utf8','-B','-u','-m','task_queue.account_service',
                         '--config',str(Path(args.config).resolve()),'--start-row',str(args.start_row),'--execute']
                with (directory/'worker.stdout.log').open('ab',buffering=0) as output, \
                        (directory/'worker.stderr.log').open('ab',buffering=0) as error:
                    output.write((json.dumps({'event':'supervisor_start_worker','at':now(),'start_row':args.start_row})+'\n').encode('utf-8'))
                    child=subprocess.Popen(command,cwd=str(PROJECT_ROOT),env=environment,stdout=output,stderr=error,
                                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    while True:
                        atomic_json(directory/'supervisor.json',{'pid':os.getpid(),'worker_pid':child.pid,
                            'state':'running','start_row':args.start_row,'updated_at':now()})
                        try:
                            code=child.wait(timeout=10)
                            break
                        except subprocess.TimeoutExpired:
                            pass
                    output.write((json.dumps({'event':'worker_exited','at':now(),'exit_code':code})+'\n').encode('utf-8'))
                atomic_json(directory/'supervisor.json',{'pid':os.getpid(),'worker_pid':None,
                    'state':'stopped' if (directory/'production.stop').exists() else 'restart_wait',
                    'exit_code':code,'updated_at':now(),'start_row':args.start_row})
                for _ in range(20):
                    if (directory/'production.stop').exists():break
                    time.sleep(1)
            return 0
    except EnvironmentInUse:
        return 0


if __name__=='__main__':raise SystemExit(main())
