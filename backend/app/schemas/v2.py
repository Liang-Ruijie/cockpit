from datetime import datetime
from time import perf_counter_ns
from typing import Literal

from pydantic import BaseModel, Field, computed_field


Role = Literal["driver", "guest", "rear_passenger"]
TaskRoute = Literal["edge_fast_path", "local_simulation", "cloud"]
RunRoute = Literal["edge_fast_path", "local_simulation", "cloud", "hybrid"]
TaskStatus = Literal[
    "success", "needs_clarification", "pending_confirm", "cancelled", "expired",
    "rejected", "failed",
]
EvidenceStatus = Literal["verified", "unchanged", "rejected", "failed"]
ActionName = Literal[
    "climate.set", "trunk.open", "trunk.close", "sliding_door.open", "sliding_door.close",
    "door.lock", "door.unlock", "door.close", "wiper.set", "nav.start", "nav.search_along_route",
    "nav.add_waypoint", "nav.remove_waypoint", "manual.query", "preference.parking", "clarify", "unsupported",
    "media.play", "media.control", "weather.query", "order.coffee", "general.advice",
]


class V2Error(Exception):
    def __init__(self, code: str, message: str, http_status: int = 409):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def elapsed_ms(start: int) -> float:
    return round((perf_counter_ns() - start) / 1_000_000, 3)


class Action(BaseModel):
    intent: ActionName
    params: dict = Field(default_factory=dict)


Coordinate = tuple[float, float]
MapSource = Literal["simulation", "amap"]


class Point(BaseModel):
    id: str
    name: str
    location: Coordinate | None = None
    address: str | None = None


class Candidate(Point):
    distance_km: float
    detour_minutes: int
    travel_minutes: int | None = None
    parking: str | None = None
    matches_parking_preference: bool = False


class CandidateBatch(BaseModel):
    id: str
    route_revision: int
    items: list[Candidate]
    source: MapSource = "simulation"


class DriveStep(BaseModel):
    instruction: str
    start_index: int


class Navigation(BaseModel):
    status: Literal["idle", "active", "arrived"] = "idle"
    origin: Point | None = None
    destination: Point | None = None
    waypoints: list[Point] = Field(default_factory=list)
    simulated_detours: dict[str, int] = Field(default_factory=dict)
    eta_minutes: int | None = None
    revision: int = 0
    candidates: CandidateBatch | None = None
    source: MapSource = "simulation"
    polyline: list[Coordinate] = Field(default_factory=list)
    steps: list[DriveStep] = Field(default_factory=list)
    distance_km: float | None = None
    duration_seconds: int | None = None


class Climate(BaseModel):
    driver: int = 26
    front_passenger: int = 26
    rear: int = 26


class Vehicle(BaseModel):
    climate: Climate = Field(default_factory=Climate)
    motion: Literal["parked", "moving"] = "parked"
    trunk: Literal["closed", "open"] = "closed"
    left_sliding_door: Literal["closed", "open"] = "closed"
    right_sliding_door: Literal["closed", "open"] = "closed"
    door_lock: Literal["locked", "unlocked"] = "locked"
    charge_port: Literal["open", "closed"] = "closed"
    wiper: Literal["off", "low", "high"] = "off"
    source: Literal["simulation"] = "simulation"


class State(BaseModel):
    vehicle: Vehicle = Field(default_factory=Vehicle)
    navigation: Navigation = Field(default_factory=Navigation)


class Evidence(BaseModel):
    source: Literal["simulation"] = "simulation"
    before: dict
    after: dict


class PendingConfirmation(BaseModel):
    operation_id: str
    action: Action
    expires_at: datetime


class Task(BaseModel):
    task_id: str
    action: Action
    route: TaskRoute
    duration_ms: float = 0
    status: TaskStatus
    message: str
    error_code: str | None = None
    execution_source: Literal["vehicle_simulator", "media_sandbox", "weather_sandbox", "amap_weather", "order_sandbox", "cloud_advice"] | None = None
    evidence_status: EvidenceStatus | None = None
    evidence: Evidence | None = None
    data: dict | None = None
    confirmation: PendingConfirmation | None = None


class TraceEvent(BaseModel):
    seq: int
    ts: datetime
    run_id: str
    task_id: str
    type: Literal["task_finished", "confirmation_resolved"]
    route: TaskRoute
    duration_ms: float
    task: Task


class NavigationCard(BaseModel):
    type: Literal["route", "route_candidates"]
    task_id: str
    navigation: Navigation


class RunRecord(BaseModel):
    schema_version: Literal["2"] = "2"
    run_id: str
    created_at: datetime
    user_input: str
    role: Role
    network_off: bool
    route: RunRoute
    duration_ms: float
    tasks: list[Task]
    trace: list[TraceEvent]

    @computed_field
    @property
    def pending_confirmations(self) -> list[PendingConfirmation]:
        return [task.confirmation for task in self.tasks if task.confirmation is not None]

    @computed_field
    @property
    def cards(self) -> list[NavigationCard]:
        return [
            NavigationCard(
                type="route_candidates" if task.action.intent == "nav.search_along_route" else "route",
                task_id=task.task_id, navigation=task.data["navigation"],
            )
            for task in self.tasks if task.data and "navigation" in task.data
        ]


class DemoEventResult(State):
    suggestion: str | None = None
    notice: str | None = None


class ClimateDraft(BaseModel):
    zone: Literal["driver", "front_passenger", "front", "rear"]
    role: Role
    expires_at: datetime
    run_id: str
    target_temp: int | None = None
    related_task_ids: list[str] = Field(default_factory=list)


class RunCreate(BaseModel):
    user_input: str = Field(min_length=1, max_length=500, pattern=r"\S")
    role: Role = "driver"
    network_off: bool = False
    candidate_batch_id: str | None = Field(default=None, max_length=64)
    session_id: str = Field(default="local", pattern=r"^[A-Za-z0-9_-]{1,64}$")


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500, pattern=r"\S")
    network_off: bool = False


class ConfirmRequest(BaseModel):
    decision: Literal["confirm", "cancel"]
    role: Role
    network_off: bool = False


class ConfirmResult(BaseModel):
    operation_id: str
    run_id: str
    task: Task


class DemoEvent(BaseModel):
    event: Literal["depart", "park", "arrive", "open_charge_port", "close_charge_port"]


class Operation(BaseModel):
    operation_id: str
    run_id: str
    task_id: str
    role: Role
    expires_at: datetime
