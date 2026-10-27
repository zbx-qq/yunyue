"""Hidden launcher for the independent ID queue; business starts only from the coordinator."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);parser.add_argument('--log',required=True)
    args=parser.parse_args();path=Path(args.log);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('ab',buffering=0) as stream:
        return subprocess.call([sys.executable,'-X','utf8','-B','-u','-m','task_queue.pipeline_ad_node','--config',args.config],
            cwd=Path(__file__).resolve().parents[1],env={**os.environ,'PYTHONUTF8':'1','PYTHONUNBUFFERED':'1'},
            stdout=stream,stderr=stream,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


if __name__=='__main__':raise SystemExit(main())
