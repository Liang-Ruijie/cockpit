import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]  # backend/


def _load_dotenv(path: Path) -> None:
    """极简 .env 加载：不覆盖已存在的环境变量（测试可优先）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


_load_dotenv(BACKEND_DIR / ".env")

DATA_DIR = Path(os.environ.get("DATA_DIR", BACKEND_DIR / "data"))
# DATABASE_URL 支持相对路径（相对 backend/）或绝对路径
_db_url = os.environ.get("DATABASE_URL", str(DATA_DIR / "cockpit.db"))
_db_path = Path(_db_url)
if not _db_path.is_absolute():
    _db_path = BACKEND_DIR / _db_path
DB_PATH = _db_path

MODEL_PROVIDER = os.environ.get("MODEL_PROVIDER", "mock")  # mock | cloud
MODEL_API_KEY = os.environ.get("MODEL_API_KEY", "")
MODEL_NAME = os.environ.get("MODEL_NAME", "deepseek-chat")
MODEL_BASE_URL = os.environ.get("MODEL_BASE_URL", "https://api.deepseek.com")
MODEL_TIMEOUT = float(os.environ.get("MODEL_TIMEOUT", "30"))
MODEL_MAX_RETRIES = int(os.environ.get("MODEL_MAX_RETRIES", "2"))

AMAP_WEB_KEY = os.environ.get("AMAP_WEB_KEY", "").strip()
AMAP_JS_KEY = os.environ.get("AMAP_JS_KEY", "").strip()
AMAP_JS_SECRET = os.environ.get("AMAP_JS_SECRET", "").strip()
TTS_WARMUP = os.environ.get("TTS_WARMUP", "0") == "1"
_tts_dir = os.environ.get("TTS_CACHE_DIR", "").strip()
TTS_CACHE_DIR = Path(_tts_dir).expanduser() if _tts_dir else None

# 空调合法温度区间
CLIMATE_TEMP_MIN = 18
CLIMATE_TEMP_MAX = 32
CLIMATE_MODES = {"LO": 17, "HI": 33}
