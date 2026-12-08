"""SQLite persistence for the versioned simulation and its run history."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from sqlite3 import Connection
from time import perf_counter_ns

from ..core.db import get_conn
from ..schemas.v2 import ClimateDraft, Navigation, Operation, Role, RunRecord, State, Task, TraceEvent, elapsed_ms


def now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def transaction():
    conn = get_conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
    finally:
        conn.close()


@contextmanager
def connection():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def task_write(conn: Connection):
    conn.execute("SAVEPOINT v2_task_write")
    try:
        yield
    except Exception:
        conn.execute("ROLLBACK TO v2_task_write")
        raise
    finally:
        conn.execute("RELEASE v2_task_write")


CLARIFICATION_TTL = timedelta(seconds=60)


def _clarification_key(session_id: str, role: Role) -> str:
    # The API's session IDs cannot contain a colon, so these keys cannot collide with legacy rows.
    return f"{role}:{session_id}"


def begin_clarification_turn(conn: Connection, session_id: str, turn_id: str, role: Role) -> ClimateDraft | None:
    timestamp = now()
    key = _clarification_key(session_id, role)
    conn.execute("DELETE FROM v2_clarifications WHERE expires_at <= ?", (timestamp.isoformat(),))
    select = "SELECT draft FROM v2_clarifications WHERE session_id = ?"
    row = conn.execute(select, (key,)).fetchone()
    draft = ClimateDraft.model_validate_json(row["draft"]) if row and row["draft"] else None
    if row is None:
        legacy = conn.execute(select, (session_id,)).fetchone()
        if legacy and legacy["draft"]:
            previous = ClimateDraft.model_validate_json(legacy["draft"])
            if previous.role == role:
                draft = previous
                conn.execute("DELETE FROM v2_clarifications WHERE session_id = ?", (session_id,))
    conn.execute(
        "INSERT INTO v2_clarifications (session_id, turn_id, expires_at, draft) VALUES (?, ?, ?, NULL) "
        "ON CONFLICT(session_id) DO UPDATE SET turn_id = excluded.turn_id, expires_at = excluded.expires_at, draft = NULL",
        (key, turn_id, (timestamp + CLARIFICATION_TTL).isoformat()),
    )
    return draft if draft and draft.role == role else None


def finish_clarification_turn(
    conn: Connection, session_id: str, turn_id: str, role: Role, draft: ClimateDraft | None,
) -> None:
    # A newer command only supersedes a slow response in the same seat and session.
    key = _clarification_key(session_id, role)
    if draft is None or draft.expires_at <= now():
        conn.execute("DELETE FROM v2_clarifications WHERE session_id = ? AND turn_id = ?", (key, turn_id))
        return
    conn.execute(
        "UPDATE v2_clarifications SET expires_at = ?, draft = ? WHERE session_id = ? AND turn_id = ?",
        (draft.expires_at.isoformat(), draft.model_dump_json(), key, turn_id),
    )


def load_state(conn: Connection) -> State:
    row = conn.execute("SELECT payload FROM v2_state WHERE id = 1").fetchone()
    return State.model_validate_json(row["payload"]) if row else State()


def save_state(conn: Connection, state: State) -> None:
    conn.execute(
        "INSERT INTO v2_state (id, payload) VALUES (1, ?) "
        "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
        (state.model_dump_json(),),
    )


def prefers_easy_parking(conn: Connection) -> bool:
    row = conn.execute("SELECT enabled FROM v2_preferences WHERE name = 'easy_parking'").fetchone()
    return row is not None and bool(row["enabled"])


def set_parking_preference(conn: Connection, enabled: bool) -> None:
    conn.execute(
        "INSERT INTO v2_preferences (name, enabled) VALUES ('easy_parking', ?) "
        "ON CONFLICT(name) DO UPDATE SET enabled = excluded.enabled",
        (enabled,),
    )


def save_run(conn: Connection, run: RunRecord) -> None:
    conn.execute(
        "INSERT INTO v2_runs (run_id, payload) VALUES (?, ?) "
        "ON CONFLICT(run_id) DO UPDATE SET payload = excluded.payload",
        (run.run_id, run.model_dump_json(exclude={"cards", "pending_confirmations"})),
    )


def load_run(conn: Connection, run_id: str) -> RunRecord | None:
    row = conn.execute("SELECT payload FROM v2_runs WHERE run_id = ?", (run_id,)).fetchone()
    return RunRecord.model_validate_json(row["payload"]) if row else None


def save_operation(conn: Connection, op: Operation) -> None:
    conn.execute(
        "INSERT INTO v2_operations (operation_id, run_id, task_id, role, expires_at) VALUES (?, ?, ?, ?, ?)",
        (op.operation_id, op.run_id, op.task_id, op.role, op.expires_at.isoformat()),
    )


def load_operation(conn: Connection, operation_id: str) -> Operation | None:
    row = conn.execute(
        "SELECT * FROM v2_operations WHERE operation_id = ?", (operation_id,),
    ).fetchone()
    return Operation.model_validate(dict(row)) if row else None


def operation_task(run: RunRecord, op: Operation) -> Task:
    return next(task for task in run.tasks if task.task_id == op.task_id)


def append_trace(run: RunRecord, task: Task, event_type: str, duration_ms: float) -> None:
    run.trace.append(TraceEvent(
        seq=len(run.trace) + 1, ts=now(), run_id=run.run_id, task_id=task.task_id,
        type=event_type, route=task.route, duration_ms=duration_ms, task=task.model_copy(deep=True),
    ))


def resolve_task(
    conn: Connection, run: RunRecord, task: Task, resolved: Task, started: int,
) -> Task:
    duration = elapsed_ms(started)
    # Confirmation wait is a user delay. Accumulate only active processing time.
    resolved.duration_ms = round(task.duration_ms + duration, 3)
    run.tasks[run.tasks.index(task)] = resolved
    append_trace(run, resolved, "confirmation_resolved", duration)
    save_run(conn, run)
    return resolved


def expire_task(conn: Connection, run: RunRecord, task: Task, started: int) -> Task:
    expired = task.model_copy(update={
        "status": "expired", "error_code": "confirmation_expired",
        "message": "确认已过期，请重新发起指令。", "confirmation": None,
    })
    return resolve_task(conn, run, task, expired, started)


def read_run(run_id: str) -> RunRecord | None:
    with connection() as conn:
        run = load_run(conn, run_id)
    if run is None or not any(t.confirmation and t.confirmation.expires_at <= now() for t in run.tasks):
        return run
    with transaction() as conn:
        run = load_run(conn, run_id)
        if run:
            for task in list(run.tasks):
                if task.confirmation and task.confirmation.expires_at <= now():
                    expire_task(conn, run, task, perf_counter_ns())
        return run


def reset_simulation(conn: Connection) -> None:
    """Reset the simulator and retire pending operations without removing process history."""
    for row in conn.execute("SELECT DISTINCT run_id FROM v2_operations").fetchall():
        run = load_run(conn, row["run_id"])
        if run:
            for task in list(run.tasks):
                if task.confirmation:
                    start = perf_counter_ns()
                    cancelled = task.model_copy(update={
                        "status": "cancelled", "error_code": "demo_reset",
                        "message": "演示已重置，操作已取消。", "confirmation": None,
                    })
                    resolve_task(conn, run, task, cancelled, start)
    conn.execute("DELETE FROM v2_clarifications")
    conn.execute("DELETE FROM v2_sandbox_media")
    revision = load_state(conn).navigation.revision + 1
    save_state(conn, State(navigation=Navigation(revision=revision)))
