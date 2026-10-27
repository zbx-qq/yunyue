"""Run in the signed-in Windows session; DPAPI and AdsPower keep the same owner."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--log', required=True)
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()
    path = Path(args.log)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('ab', buffering=0) as stream:
        return subprocess.call([sys.executable, '-X', 'utf8', '-B', '-u', '-m', 'task_queue.ad_id_backfill',
                                '--config', args.config, '--execute', '--limit', str(args.limit)],
                               cwd=Path(__file__).resolve().parents[1],
                               env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1'},
                               stdout=stream, stderr=stream,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


if __name__ == '__main__':
    raise SystemExit(main())
