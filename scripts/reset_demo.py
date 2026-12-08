"""重置 V2 演示车况和路线，保留运行记录及停车偏好。

演示库独立于开发库，位于 backend/data/demo/。
用法：cd backend && .venv/bin/python ../scripts/reset_demo.py
"""
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

# 独立演示库（在 .gitignore 覆盖的 data/ 内）
os.environ["DATA_DIR"] = str(BACKEND / "data" / "demo")
os.environ["DATABASE_URL"] = str(BACKEND / "data" / "demo" / "cockpit.db")

from app.core.db import init_db, reset_demo_data  # noqa: E402

init_db()
reset_demo_data()
print("V2 演示车况和路线已重置。三温区恢复到 26°C，运行记录和停车偏好保留。")
