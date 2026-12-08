import json
import logging
from queue import Queue
from threading import Thread

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse

from ..core import config
from ..schemas.v2 import ConfirmRequest, ConfirmResult, DemoEvent, DemoEventResult, RunCreate, RunRecord, SpeechRequest, State, Task, V2Error
from ..services import model_client, v2_orchestrator, v2_repository as repo, vehicle_control

router = APIRouter(prefix="/api/v2", tags=["cockpit-v2"])
logger = logging.getLogger(__name__)


def _http_error(exc: V2Error, result: ConfirmResult | None = None) -> HTTPException:
    detail = {"error": {"code": exc.code, "message": str(exc)}}
    if result is not None:
        detail["result"] = result.model_dump(mode="json")
    return HTTPException(status_code=exc.http_status, detail=detail)


@router.post("/runs")
def create_run(body: RunCreate) -> RunRecord:
    return v2_orchestrator.run(body)


@router.post("/runs/stream")
def stream_run(body: RunCreate) -> StreamingResponse:
    def events():
        messages: Queue[dict] = Queue()

        def progress(task: Task) -> None:
            messages.put({"type": "progress", "task": task.model_dump(mode="json")})

        def execute() -> None:
            try:
                record = v2_orchestrator.run(body, on_progress=progress)
                messages.put({"type": "complete", "record": record.model_dump(mode="json")})
            except Exception:
                logger.exception("V2 streamed run failed")
                messages.put({"type": "error", "message": "执行结果未完整返回，请先核对车况。"})

        Thread(target=execute, name="cockpit-run", daemon=True).start()
        while True:
            event = messages.get()
            yield json.dumps(event, ensure_ascii=False) + "\n"
            if event["type"] != "progress":
                break

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@router.get("/config")
def public_config() -> dict:
    js_ready = bool(config.AMAP_JS_KEY and config.AMAP_JS_SECRET)
    return {"map": {"enabled": js_ready, "key": config.AMAP_JS_KEY if js_ready else None,
                    "service_host": "/_AMapService" if js_ready else None}}


@router.get("/state")
def get_state() -> State:
    with repo.connection() as conn:
        return repo.load_state(conn)


@router.post("/demo/events")
def apply_event(body: DemoEvent) -> DemoEventResult:
    with repo.transaction() as conn:
        state = repo.load_state(conn)
        if body.event in ("open_charge_port", "close_charge_port"):
            if state.vehicle.motion != "parked":
                raise _http_error(V2Error("vehicle_not_parked", "请驻车后操作模拟充电口盖。"))
            opened = body.event == "open_charge_port"
            state.vehicle.charge_port = "open" if opened else "closed"
            repo.save_state(conn, state)
            notice = ("模拟充电口盖已打开，左侧移门暂不可开启。" if opened else "模拟充电口盖已关闭。")
            return DemoEventResult(vehicle=state.vehicle, navigation=state.navigation, notice=notice)
        suggestion = None
        if body.event == "depart":
            open_parts = vehicle_control.open_body_parts(state.vehicle)
            if state.vehicle.charge_port == "open":
                open_parts.append("充电口盖")
            if open_parts:
                raise _http_error(V2Error(
                    "body_open", f"检测到{'、'.join(open_parts)}尚未关闭，请先关闭后再切入 D 挡行驶。", 422,
                ))
        notice = None
        state.vehicle.motion = "moving" if body.event == "depart" else "parked"
        # The demo departure represents driving above the manual's 8 km/h threshold.
        if body.event == "depart" and state.vehicle.door_lock == "unlocked":
            state.vehicle.door_lock = "locked"
            notice = "行车自动落锁。"
        if body.event == "arrive" and state.navigation.status == "active":
            state.navigation.status = "arrived"
            state.navigation.revision += 1
            state.navigation.candidates = None
            if destination := state.navigation.destination:
                suggestion = f"已抵达{destination.name}，需要打开电动尾门或找附近好停车的店吗？"
        repo.save_state(conn, state)
        return DemoEventResult(vehicle=state.vehicle, navigation=state.navigation, suggestion=suggestion, notice=notice)


@router.post("/confirmations/{operation_id}")
def confirm_operation(operation_id: str, body: ConfirmRequest) -> ConfirmResult:
    try:
        result = v2_orchestrator.resolve_confirmation(operation_id, body)
    except V2Error as exc:
        raise _http_error(exc) from exc
    if result.task.status in ("expired", "rejected", "failed"):
        raise _http_error(V2Error(result.task.error_code or "confirmation_failed", result.task.message), result)
    return result


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> RunRecord:
    run = repo.read_run(run_id)
    if run is None:
        raise _http_error(V2Error("run_not_found", "没有找到运行记录。", 404))
    return run


@router.post("/asr")
async def transcribe_voice(request: Request, network_off: bool = False) -> dict:
    if network_off:
        raise _http_error(V2Error("network_unavailable", "模拟断网模式下无法使用云端语音识别，请直接输入文字。", 503))
    audio_bytes = await request.body()
    if len(audio_bytes) <= 44:
        raise _http_error(V2Error("invalid_audio", "录音时间太短，请再试一次。", 422))
    if len(audio_bytes) > 8 * 1024 * 1024:
        raise _http_error(V2Error("audio_too_large", "录音文件超过 8 MiB 上限，请缩短说话时长。", 413))
    try:
        return model_client.transcribe_audio(audio_bytes)
    except model_client.ModelCallError as exc:
        status = 503 if exc.code in {"missing_key", "timeout"} else 502
        raise _http_error(V2Error(exc.code, str(exc), status)) from exc


@router.post("/tts", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
def speak(body: SpeechRequest) -> Response:
    if body.network_off:
        raise _http_error(V2Error("network_unavailable", "模拟断网模式下无法使用云端语音播报。", 503))
    try:
        audio = model_client.synthesize_speech(body.text.strip())
    except model_client.ModelCallError as exc:
        status = 503 if exc.code in {"missing_key", "timeout"} else 502
        raise _http_error(V2Error(exc.code, str(exc), status)) from exc
    return Response(content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.get("/runs/{run_id}/trace.jsonl", response_class=PlainTextResponse)
def export_trace(run_id: str):
    run = get_run(run_id)
    header = {"type": "export_header", "schema_version": run.schema_version,
              "run_id": run.run_id, "exported_at": repo.now().isoformat()}
    lines = [json.dumps(header, ensure_ascii=False), *(event.model_dump_json() for event in run.trace)]
    return "\n".join(lines) + "\n"
