"""Hidden scheduled-task launcher for the independent standby node."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--log', required=True, type=Path)
    args = parser.parse_args()
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open('a', encoding='utf-8', buffering=1) as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            print('Page completion standby starting; real execution requires both explicit gates.', flush=True)
            sys.argv = [sys.argv[0], '--config', args.config]
            from task_queue.page_completion_node import main as serve
            serve()


if __name__ == '__main__':
    main()
