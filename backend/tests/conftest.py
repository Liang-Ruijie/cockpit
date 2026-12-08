import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# 在导入 app 之前，把数据指向临时目录（不碰真实数据）
_TMP = tempfile.mkdtemp(prefix="cockpit-test-")
os.environ["DATABASE_URL"] = str(Path(_TMP) / "test.db")
os.environ["DATA_DIR"] = str(Path(_TMP) / "data")
os.environ["MODEL_PROVIDER"] = "mock"
os.environ["AMAP_WEB_KEY"] = ""
os.environ["AMAP_JS_KEY"] = ""
os.environ["AMAP_JS_SECRET"] = ""
os.environ["TTS_CACHE_DIR"] = ""
os.environ["TTS_WARMUP"] = "0"

import pytest
from fastapi.testclient import TestClient

from app.core.db import init_db, reset_db
from app.main import app


@pytest.fixture()
def client():
    init_db()
    reset_db()
    with TestClient(app) as c:
        yield c
