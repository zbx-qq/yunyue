"""从仓库外 DPAPI 配置读取回传认证，再启动审批消费者。"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    config = Path(os.environ['LOCALAPPDATA']) / 'Yunyue/deployment/report.dpapi'
    try:
        from billing.test_secrets import _crypt
        headers = json.loads(_crypt(config.read_bytes(), decrypt=True))
        for name in ('X_ACCESS_KEY', 'ACCESS_TOKEN', 'ADSPOWER_API_KEY'):
            if headers.get(name):
                os.environ[name] = headers[name]
        if not os.environ.get('X_ACCESS_KEY'):
            raise ValueError('回传认证不可用')
    except Exception:
        print('回传认证配置不可用，消费者未启动', file=sys.stderr)
        return 1
    from task_queue.worker import main as run
    return run()


if __name__ == '__main__':
    raise SystemExit(main())
