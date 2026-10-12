"""统一使用仓库根目录，不因模块搬迁改变运行数据路径。"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
