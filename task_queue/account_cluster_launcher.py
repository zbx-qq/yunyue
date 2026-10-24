"""Hidden scheduled-task entry: preserve stdout/stderr without placing credentials in arguments."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--role', choices=('coordinator', 'node'), required=True)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--log', required=True, type=Path)
    args = parser.parse_args()
    args.log.parent.mkdir(parents=True, exist_ok=True)
    python = Path(sys.executable).with_name('python.exe')
    module = 'task_queue.account_cluster' if args.role == 'coordinator' else 'task_queue.account_cluster_node'
    environment = {**os.environ, 'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1'}
    with args.log.open('ab', buffering=0) as stream:
        process = subprocess.run([str(python), '-X', 'utf8', '-B', '-u', '-m', module, '--config', str(args.config)],
            cwd=Path(__file__).resolve().parents[1], env=environment, stdout=stream, stderr=stream,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return process.returncode


if __name__ == '__main__':
    raise SystemExit(main())
