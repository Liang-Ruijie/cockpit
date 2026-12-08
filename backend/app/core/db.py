import sqlite3
from contextlib import closing

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS v2_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v2_clarifications (
    session_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    draft TEXT
);
CREATE TABLE IF NOT EXISTS v2_preferences (
    name TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
);
CREATE TABLE IF NOT EXISTS v2_runs (
    run_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v2_operations (
    operation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    role TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE (run_id, task_id)
);
CREATE INDEX IF NOT EXISTS v2_operations_run ON v2_operations (run_id);
CREATE TABLE IF NOT EXISTS v2_sandbox_media (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    title TEXT NOT NULL,
    playback TEXT NOT NULL CHECK (playback IN ('playing', 'paused'))
);
CREATE TABLE IF NOT EXISTS v2_sandbox_orders (
    operation_id TEXT PRIMARY KEY,
    merchant TEXT NOT NULL,
    product TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 4),
    total_yuan INTEGER NOT NULL CHECK (total_yuan > 0)
);
"""


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    # Existing databases may contain historical V1 tables. Leave them untouched.
    with closing(get_conn()) as conn:
        conn.executescript(SCHEMA)


def reset_db() -> None:
    """Clear the V2 test data and restore the default simulation state."""
    with closing(get_conn()) as conn, conn:
        conn.execute("DELETE FROM v2_sandbox_orders")
        conn.execute("DELETE FROM v2_sandbox_media")
        conn.execute("DELETE FROM v2_operations")
        conn.execute("DELETE FROM v2_runs")
        conn.execute("DELETE FROM v2_state")
        conn.execute("DELETE FROM v2_preferences")
        conn.execute("DELETE FROM v2_clarifications")


def reset_demo_data() -> None:
    """Reset the V2 simulator while preserving run history and preferences."""
    from ..services.v2_repository import reset_simulation, transaction

    with transaction() as conn:
        reset_simulation(conn)
