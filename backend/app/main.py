from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .api.v2 import router as v2_router
from .core import config
from .core.db import init_db
from .services.model_client import start_speech_warmup

# 产品文件夹 = backend/ 的上一级
PRODUCT_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIST = PRODUCT_DIR / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    start_speech_warmup()
    yield


app = FastAPI(title="Cockpit Agent Lab", version="2.5.0", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc: HTTPException):
    # 统一错误结构 {"error":{"code","message"}}，不泄露堆栈
    return JSONResponse(status_code=exc.status_code, content=exc.detail)


app.include_router(v2_router)


@app.get("/_AMapService/{path:path}", include_in_schema=False)
def amap_js_service(path: str, request: Request) -> Response:
    # Fixed upstream paths. Never redirect the browser to a URL containing the secret.
    upstreams = {"v4/map/styles": "https://webapi.amap.com", "v4/map/style": "https://webapi.amap.com"}
    upstream = upstreams.get(path)
    if (not upstream or not config.AMAP_JS_KEY or not config.AMAP_JS_SECRET
            or request.query_params.get("key", config.AMAP_JS_KEY) != config.AMAP_JS_KEY):
        raise HTTPException(status_code=404, detail="Map resource not configured")
    params = [(key, value) for key, value in request.query_params.multi_items() if key not in {"key", "jscode"}]
    params.extend([("key", config.AMAP_JS_KEY), ("jscode", config.AMAP_JS_SECRET)])
    try:
        response = httpx.get(f"{upstream}/{path}", params=params, timeout=5.0)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Map resource unavailable") from exc
    if response.is_redirect:
        raise HTTPException(status_code=502, detail="Map resource unavailable")
    return Response(content=response.content, status_code=response.status_code, headers={
        "Content-Type": response.headers.get("Content-Type", "application/octet-stream"),
        "Cache-Control": response.headers.get("Cache-Control", "private, max-age=300"),
    })

# 正式前端（构建产物）；未构建时给出提示
if (FRONTEND_DIST / "index.html").exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
else:

    @app.get("/")
    def _frontend_not_built():
        return {"message": "前端未构建，请先执行 cd frontend && npm install && npm run build"}
