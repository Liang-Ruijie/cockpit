"""Route explicit V2 commands and persist the outcome of every task."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from sqlite3 import Connection
from time import perf_counter_ns
from uuid import uuid4

from ..core import config
from ..schemas.v2 import (
    Action, ClimateDraft, ConfirmRequest, ConfirmResult, Evidence, Operation, PendingConfirmation, RunCreate, RunRecord,
    Navigation, Role, State, Task, TaskRoute, V2Error, elapsed_ms,
)
from . import ecosystem, navigation, v2_intent, v2_manual, v2_repository as repo, vehicle_control
from .fast_intent import accepts_temperature_offer, clarify, climate_slot, independent, local_plan, temperature_reply

CONFIRMATION_TTL = timedelta(seconds=120)


@dataclass(frozen=True)
class PlannedTask:
    action: Action
    route: TaskRoute
    planning_ns: int = 0
    error: V2Error | None = None
    route_revision: int | None = None


def _failure(task: Task, exc: V2Error) -> Task:
    clarification = exc.code in {"side_required", "waypoint_required"}
    rejected = exc.code in {"unauthorized", "vehicle_not_parked", "invalid_param", "invalid_destination", "body_open", "charge_port_open"}
    status = "needs_clarification" if clarification else "rejected" if rejected else "failed"
    evidence = None if clarification or task.action.intent not in vehicle_control.CAPABILITY_REGISTRY else status
    return task.model_copy(update={
        "status": status, "message": str(exc), "error_code": exc.code,
        "evidence_status": evidence, "confirmation": None,
    })


def _vehicle_feedback(intent: str, evidence: Evidence, description: str) -> str:
    if intent == "climate.set":
        messages = []
        for field, after in evidence.after.items():
            before = evidence.before[field]
            zone = vehicle_control.ZONE_LABELS[field.split(".", 1)[1]]
            after_label = vehicle_control.temperature_label(after)
            if before == after:
                messages.append(f"{zone}温度当前已是 {after_label}，无需调整。")
            else:
                direction = "调高" if after > before else "调低"
                before_label = vehicle_control.temperature_label(before)
                messages.append(f"已为您将{zone}温度从 {before_label} {direction}至 {after_label}。")
        return "".join(messages)
    if intent == "wiper.set" and evidence.before != evidence.after:
        before = vehicle_control.WIPER_LABELS[evidence.before["wiper"]]
        after = vehicle_control.WIPER_LABELS[evidence.after["wiper"]]
        return f"已将雨刮从{before}调至{after}。"
    if intent == "door.close":
        changed = [vehicle_control.BODY_PART_LABELS[field] for field in evidence.after
                   if evidence.before[field] != evidence.after[field]]
        if changed:
            return f"已关闭{'、'.join(changed)}。" + description
        return "左右移门当前均已关闭。" + description if description else "移门和尾门当前均已关闭。"
    prefix = "原状态已满足。" if evidence.before == evidence.after else "已从模拟车况读回确认。"
    return prefix + description


def _vehicle_result(conn: Connection, state: State, task: Task, target: dict, description: str) -> Task:
    evidence_status, evidence = vehicle_control.apply_and_verify(conn, state, target)
    return task.model_copy(update={
        "status": "success", "message": _vehicle_feedback(task.action.intent, evidence, description), "confirmation": None,
        "evidence_status": evidence_status, "evidence": evidence,
    })


def _confirmation(task: Task, role: Role, run_id: str, message: str) -> tuple[Task, Operation]:
    operation = Operation(operation_id=uuid4().hex, run_id=run_id, task_id=task.task_id,
                          role=role, expires_at=repo.now() + CONFIRMATION_TTL)
    pending = PendingConfirmation(operation_id=operation.operation_id, action=task.action, expires_at=operation.expires_at)
    return task.model_copy(update={"status": "pending_confirm", "message": message, "confirmation": pending}), operation


def _vehicle_task(conn: Connection, task: Task, role: Role, run_id: str, state: State) -> tuple[Task, Operation | None]:
    capability = vehicle_control.check_access(task.action, role, state)
    target, description = vehicle_control.target_fields(task.action, state)
    if capability.require_confirm:
        return _confirmation(task, role, run_id, "请确认这次车控操作。")
    return _vehicle_result(conn, state, task, target, description), None


@dataclass(frozen=True)
class NavigationPlan:
    before: Navigation
    after: Navigation
    message: str
    offline_preview: bool = False


def _prepare_navigation(action: Action, body: RunCreate, planned_for: int | None,
                        turn_batch_id: str | None = None) -> NavigationPlan:
    navigation.authorize(action.intent, body.role)
    with repo.connection() as conn:
        route = repo.load_state(conn).navigation
        prefer_parking = repo.prefers_easy_parking(conn)
    if planned_for is not None and planned_for != route.revision:
        raise V2Error("route_changed", "查询期间路线已变更，请重新查找。")
    online = not body.network_off
    if action.intent == "nav.start":
        updated = navigation.start_route(route, action.params["destination"], online=online)
        provider = "高德" if updated.source == "amap" else "模拟"
        return NavigationPlan(route, updated, f"已建立前往{updated.destination.name}的{provider}路线。")
    if action.intent == "nav.add_waypoint":
        updated = navigation.add_waypoint(route, action, body.candidate_batch_id or turn_batch_id, online=online)
        return NavigationPlan(route, updated, navigation.waypoint_feedback(route, updated))
    if action.intent == "nav.remove_waypoint":
        updated, removed = navigation.remove_waypoint(route, action, online=online)
        eta = f"，预计用时 {updated.eta_minutes} 分钟" if updated.eta_minutes is not None else ""
        return NavigationPlan(route, updated, f"已移除途经点{removed.name}，终点仍是{updated.destination.name}{eta}。")
    nearby = action.params.get("nearby", False)
    try:
        batch = navigation.search_route(
            route, action.params.get("category"), keyword=action.params.get("keyword"),
            prefer_parking=prefer_parking, online=online, nearby=nearby,
        )
    except V2Error:
        if body.network_off:
            raise V2Error("network_unavailable", "模拟断网，沿途查询失败，原路线已保留。", 503) from None
        raise
    updated = route.model_copy(update={"candidates": batch})
    if body.network_off:
        return NavigationPlan(route, updated, "模拟断网，实时找店暂停，已保留原路线并显示模拟候选。", True)
    provider = "高德" if batch.source == "amap" else "模拟"
    scope = "附近" if nearby and route.status != "active" else "沿途"
    return NavigationPlan(route, updated, f"找到 {len(batch.items)} 个{provider}{scope}地点。")


def _navigation_task(conn: Connection, task: Task, plan: NavigationPlan) -> Task:
    state = repo.load_state(conn)
    before = plan.before
    if state.navigation.revision != before.revision or (
        task.action.intent == "nav.add_waypoint" and state.navigation.candidates != before.candidates
    ):
        raise V2Error("route_changed", "查询期间路线已变更，请重新查找。")
    data = {"navigation": plan.after.model_dump()}
    if plan.offline_preview:
        return task.model_copy(update={"status": "failed", "message": plan.message,
                                       "error_code": "network_unavailable", "data": data})
    state.navigation = plan.after
    repo.save_state(conn, state)
    return task.model_copy(update={"status": "success", "message": plan.message, "data": data})


def _route(action: Action) -> TaskRoute:
    if action.intent in vehicle_control.CAPABILITY_REGISTRY:
        return "edge_fast_path"
    return "local_simulation"


def _read_only_reply(task: Task, body: RunCreate) -> Task:
    with repo.connection() as conn:
        state = repo.load_state(conn)
    return ecosystem.weather(task, state, online=not body.network_off)


def _record_task(
    conn: Connection, record: RunRecord, task: Task, started: int, task_start: int,
) -> None:
    task.duration_ms = elapsed_ms(task_start)
    record.tasks.append(task)
    repo.append_trace(record, task, "task_finished", task.duration_ms)
    record.duration_ms = elapsed_ms(started)
    repo.save_run(conn, record)


def _is_closed_action(action: Action) -> bool:
    intent = action.intent
    if intent == "nav.start":
        return action.params["destination"] in navigation.DESTINATIONS
    if intent == "nav.add_waypoint":
        return type(action.params.get("ordinal")) is int
    if intent == "nav.remove_waypoint":
        return True
    if intent.startswith("sliding_door."):
        return action.params.get("side") in ("left", "right")
    return intent in vehicle_control.CAPABILITY_REGISTRY or intent == "preference.parking"


def _clarify_competing_searches(planned: list[PlannedTask]) -> list[PlannedTask]:
    lookups = [item for item in planned if item.action.intent == "nav.search_along_route"]
    if len(lookups) < 2:
        return planned
    keywords = list(dict.fromkeys(
        item.action.params.get("keyword") or navigation.KEYWORDS.get(item.action.params.get("category"), "餐厅")
        for item in lookups
    ))
    question = (f"想先看{'、'.join(keywords[:-1])}，还是{keywords[-1]}？" if len(keywords) > 1
                else f"本轮只能显示一组候选，请说明希望按什么条件查找{keywords[0]}。")
    # A same-turn selection must never use an older candidate batch while the search is unresolved.
    dependent = [item for item in planned if item.action.intent in {"nav.search_along_route", "nav.add_waypoint"}]
    route = "cloud" if any(item.route == "cloud" for item in dependent) else "local_simulation"
    return [item for item in planned if item not in dependent] + [
        PlannedTask(clarify(question), route, sum(item.planning_ns for item in dependent)),
    ]


def _plan(body: RunCreate) -> list[PlannedTask]:
    cloud_enabled = not body.network_off and config.MODEL_PROVIDER == "cloud"
    clauses = local_plan(body.user_input, clean_open=not cloud_enabled)
    if cloud_enabled:
        clauses = [(text, action if action and (action.intent == "clarify" or _is_closed_action(action)) else None)
                   for text, action in clauses]
    clauses = v2_intent.resolve_address_clauses(clauses)
    if len(clauses) == 1:
        text, known = clauses[0]
        if known is None and (refusal := v2_intent.direct_advice_refusal(text)):
            return [PlannedTask(refusal, "local_simulation")]
        if known is None and v2_manual.is_manual_question(body.user_input) and (
            v2_manual.DOCUMENT.search(text) or not ecosystem.WEATHER.search(text)
        ):
            return [PlannedTask(Action(intent="manual.query"), "local_simulation")]

    clauses = [
        (text, action or v2_intent.explicit_unsupported(text) or v2_intent.direct_advice_refusal(text))
        for text, action in clauses
    ]
    unresolved = {i: text for i, (text, action) in enumerate(clauses, 1) if action is None}
    resolved: dict[int, list[Action]] = {}
    planning_ns = 0
    route_revision = None
    if unresolved and cloud_enabled:
        with repo.connection() as conn:
            state = repo.load_state(conn)
        route_revision = state.navigation.revision
        batch = state.navigation.candidates
        candidate_names = (
            [candidate.name for candidate in batch.items]
            if batch and batch.route_revision == route_revision and body.candidate_batch_id in (None, batch.id) else []
        )
        start = perf_counter_ns()
        try:
            resolved = v2_intent.interpret(
                body.user_input, body.role, unresolved, state.vehicle.climate.model_dump(), candidate_names,
            )
        except V2Error as exc:
            return [PlannedTask(clarify(), "cloud", perf_counter_ns() - start, error=exc)]
        planning_ns = perf_counter_ns() - start

    planned = []
    for i, (text, action) in enumerate(clauses, 1):
        if i in resolved:
            for item in resolved[i]:
                revision = route_revision if item.intent in {"nav.add_waypoint", "nav.search_along_route"} else None
                planned.append(PlannedTask(item, "cloud", planning_ns, route_revision=revision))
                # The Planner request is shared. Charge its time once.
                planning_ns = 0
        else:
            if action is None:
                action = (Action(intent="manual.query", params={"question": text})
                          if v2_manual.is_manual_question(text) else
                          ecosystem.recognize(text, offline=body.network_off) or clarify())
            route = _route(action)
            if cloud_enabled and _is_closed_action(action):
                route = "edge_fast_path"
            planned.append(PlannedTask(action, route))

    if len(planned) > 4:
        message = "单次最多支持 4 条独立指令，请分段下达。"
        return [PlannedTask(clarify(message), "cloud", sum(item.planning_ns for item in planned))]
    actions = [item.action for item in planned]
    ambiguous_offline = not cloud_enabled and len(actions) > 1 and any(
        action.intent == "clarify" and not climate_slot(action)
        and action.params.get("message") != v2_intent.ADDRESS_QUESTION for action in actions
    )
    planned = _clarify_competing_searches(planned)
    if ambiguous_offline or not independent([item.action for item in planned]):
        message = ("部分指令还不明确，请补充要操作的对象或参数。" if ambiguous_offline else
                   "这些指令会对同一对象发出不同操作，请说明要保留哪一个。")
        duration = sum(item.planning_ns for item in planned)
        return [PlannedTask(clarify(message), "cloud" if resolved else "local_simulation", duration)]

    def order(item: PlannedTask) -> int:
        intent = item.action.intent
        if intent in vehicle_control.CAPABILITY_REGISTRY or intent == "preference.parking":
            return 0
        if intent == "nav.start":
            return 1
        if intent in {"nav.search_along_route", "nav.add_waypoint", "nav.remove_waypoint"}:
            return 2
        # Give the completed results first, then ask for any missing parameters.
        return 4 if intent == "clarify" else 3

    scheduled = []
    seen_nav_start: set[str] = set()
    for item in sorted(planned, key=order):
        if item.action.intent == "nav.start":
            dest = str(item.action.params.get("destination") or "")
            if dest in seen_nav_start:
                continue
            seen_nav_start.add(dest)
        capability = vehicle_control.CAPABILITY_REGISTRY.get(item.action.intent)
        if capability and capability.require_confirm and any(old.action == item.action for old in scheduled):
            continue
        scheduled.append(item)
    return scheduled


def run(body: RunCreate, on_progress: Callable[[Task], None] | None = None) -> RunRecord:
    started = perf_counter_ns()
    run_id = uuid4().hex
    with repo.transaction() as conn:
        previous = repo.begin_clarification_turn(conn, body.session_id, run_id, body.role)
    answer = temperature_reply(body.user_input)
    target = answer[0] if answer else None
    if previous and previous.target_temp is not None and accepts_temperature_offer(body.user_input):
        target = previous.target_temp
    follow_up = target is not None and previous is not None
    if follow_up and previous:
        action = Action(intent="climate.set", params={"zone": previous.zone, "target_temp": target})
        plan = [PlannedTask(action, "edge_fast_path")]
    elif answer and answer[1]:
        plan = [PlannedTask(clarify("请先说明要调整哪个温区。"), "local_simulation")]
    elif accepts_temperature_offer(body.user_input):
        plan = [PlannedTask(clarify(), "local_simulation")]
    else:
        plan = _plan(body)
    routes = {item.route for item in plan}
    record = RunRecord(
        run_id=run_id, created_at=repo.now(), user_input=body.user_input, role=body.role,
        network_off=body.network_off, route=next(iter(routes)) if len(routes) == 1 else "hybrid",
        duration_ms=0, tasks=[], trace=[],
    )
    draft = None
    route_revision = None
    route_batch_id = None
    route_start_failed = False
    lookup_failed = False
    for i, item in enumerate(plan, 1):
        action, route = item.action, item.route
        task_start = perf_counter_ns() - item.planning_ns
        task = Task(task_id=f"t{i}", action=action, route=route,
                    status="needs_clarification", message="请选择明确的操作。",
                    execution_source="vehicle_simulator" if action.intent in vehicle_control.CAPABILITY_REGISTRY
                    else "amap_weather" if action.intent == "weather.query" and not body.network_off and config.AMAP_WEB_KEY
                    else ecosystem.SOURCES.get(action.intent))
        nav_plan = None
        task_error = item.error
        if task_error is None and action.intent == "weather.query":
            try:
                task = _read_only_reply(task, body)
            except V2Error as exc:
                task_error = exc
        if task_error is None and action.intent.startswith("nav."):
            try:
                if route_start_failed or (action.intent == "nav.add_waypoint" and lookup_failed):
                    raise V2Error("route_prerequisite_failed", "同轮的前置路线任务未完成，请重新发起。")
                expected_revision = route_revision if route_revision is not None else item.route_revision
                nav_plan = _prepare_navigation(action, body, expected_revision, route_batch_id)
            except V2Error as exc:
                task_error = exc
        with repo.transaction() as conn:
            operation = None
            try:
                with repo.task_write(conn):
                    if task_error:
                        raise task_error
                    if action.intent in vehicle_control.CAPABILITY_REGISTRY:
                        state = repo.load_state(conn)
                        zone, requested = action.params.get("zone"), action.params.get("target_temp")
                        if (action.intent == "climate.set" and zone in vehicle_control.ZONE_LABELS
                                and type(requested) is int
                                and not vehicle_control.supported_temperature(requested)):
                            vehicle_control.check_access(action, body.role, state)
                            upper = requested > config.CLIMATE_TEMP_MAX
                            limit = config.CLIMATE_TEMP_MAX if upper else config.CLIMATE_TEMP_MIN
                            label = vehicle_control.ZONE_LABELS[zone]
                            bound = "最高" if upper else "最低"
                            task.message = f"{label}空调{bound}支持 {limit} 度，要为您调到 {limit} 度吗？"
                            expiry = previous.expires_at if follow_up and previous else repo.now() + repo.CLARIFICATION_TTL
                            if draft is None:
                                draft = ClimateDraft(zone=zone, role=body.role, run_id=run_id, expires_at=expiry,
                                                     target_temp=limit, related_task_ids=[s.task_id for s in record.tasks])
                                task.data = {"clarification_expires_at": expiry.isoformat(), "suggested_temperature": limit}
                            else:
                                task.message = f"{label}空调{bound}支持 {limit} 度，请同时说出这个温区和温度。"
                        else:
                            task, operation = _vehicle_task(conn, task, body.role, record.run_id, state)
                            if follow_up and previous:
                                task.data = {"clarified_run_id": previous.run_id}
                    elif action.intent == "clarify":
                        task.message = action.params["message"]
                        if zone := climate_slot(action):
                            vehicle_control.check_access(
                                Action(intent="climate.set", params={"zone": zone}), body.role, repo.load_state(conn),
                            )
                            if draft is None:
                                expires_at = repo.now() + repo.CLARIFICATION_TTL
                                draft = ClimateDraft(
                                    zone=zone, role=body.role, run_id=run_id, expires_at=expires_at,
                                    related_task_ids=[sibling.task_id for sibling in record.tasks],
                                )
                                task.data = {"clarification_expires_at": expires_at.isoformat()}
                            else:
                                task.message += "请同时说出这个温区和温度。"
                    elif action.intent == "manual.query":
                        task = v2_manual.answer(task, action.params.get("question", body.user_input))
                    elif action.intent == "unsupported":
                        task.status = "rejected"
                        task.error_code = "unsupported"
                        task.message = action.params["message"]
                    elif action.intent == "preference.parking":
                        enabled = action.params["enabled"]
                        repo.set_parking_preference(conn, enabled)
                        task.status = "success"
                        task.message = "已记住您的停车偏好。" if enabled else "已清除您的停车偏好。"
                        task.data = {"prefer_easy_parking": enabled}
                    elif action.intent in ecosystem.SOURCES and action.intent != "weather.query":
                        if body.network_off:
                            raise V2Error("network_unavailable", "模拟断网，生态服务暂不可用。", 503)
                        state = repo.load_state(conn)
                        if action.intent == "order.coffee":
                            order, message = ecosystem.preview_order(action, body.role, state)
                            task.data = {"order": order}
                            task, operation = _confirmation(task, body.role, run_id, message)
                        else:
                            task = ecosystem.run_media(conn, task)
                    elif nav_plan is not None:
                        task = _navigation_task(conn, task, nav_plan)
            except V2Error as exc:
                task = _failure(task, exc)

            _record_task(conn, record, task, started, task_start)
            if operation:
                repo.save_operation(conn, operation)
            if i == len(plan):
                repo.finish_clarification_turn(conn, body.session_id, run_id, body.role, draft)

        if on_progress is not None and i < len(plan) and action.intent == "climate.set" and task.status == "success":
            on_progress(task)

        if action.intent == "nav.start":
            route_start_failed = task.status != "success"
        if action.intent == "nav.search_along_route":
            lookup_failed = task.status != "success"
        if nav_plan is not None and task.status == "success":
            route_revision = nav_plan.after.revision
            route_batch_id = nav_plan.after.candidates.id if nav_plan.after.candidates else None
    return record


def _confirm_task(conn: Connection, task: Task, operation: Operation) -> Task:
    try:
        state = repo.load_state(conn)
        if task.action.intent == "order.coffee":
            with repo.task_write(conn):
                return ecosystem.confirm_order(conn, task, operation.operation_id, operation.role, state)
        capability = vehicle_control.check_access(task.action, operation.role, state)
        if not capability.require_confirm:
            raise V2Error("confirmation_invalid", "当前动作不适用该确认。")
        target, description = vehicle_control.target_fields(task.action, state)
        with repo.task_write(conn):
            return _vehicle_result(conn, state, task, target, description)
    except V2Error as exc:
        return _failure(task, exc)


def resolve_confirmation(operation_id: str, body: ConfirmRequest) -> ConfirmResult:
    started = perf_counter_ns()
    with repo.transaction() as conn:
        operation = repo.load_operation(conn, operation_id)
        if operation is None:
            raise V2Error("operation_not_found", "没有找到待确认操作。", 404)
        if body.role != operation.role:
            raise V2Error("unauthorized", "这项操作由其他音区发起，请切回发起音区确认或取消。", 403)
        record = repo.load_run(conn, operation.run_id)
        if record is None:
            raise V2Error("run_not_found", "没有找到运行记录。", 404)
        task = repo.operation_task(record, operation)
        if task.status == "pending_confirm":
            if repo.now() >= operation.expires_at:
                task = repo.expire_task(conn, record, task, started)
            else:
                if body.decision == "cancel":
                    resolved = task.model_copy(update={
                        "status": "cancelled", "message": "操作已取消。", "confirmation": None,
                    })
                else:
                    if body.network_off and task.action.intent == "order.coffee":
                        raise V2Error("network_unavailable", "模拟断网，恢复联网后可再次确认订单。", 503)
                    resolved = _confirm_task(conn, task, operation)
                task = repo.resolve_task(conn, record, task, resolved, started)
        return ConfirmResult(operation_id=operation_id, run_id=record.run_id, task=task)
