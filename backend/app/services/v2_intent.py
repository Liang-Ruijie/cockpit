"""Validate the cloud plan's shape and pass typed actions to backend policy."""
import re

from ..core.config import CLIMATE_MODES
from ..schemas.v2 import Action, Role, V2Error
from . import ecosystem, model_client, v2_manual
from .fast_intent import CN_NUMS, QUESTION, _parse_temp, ask_temperature, canonical_place, clean_spoken_text, clarify, generic_door_close, search_keyword

TEMPERATURE_NUMBER = re.compile(
    r"(?<![\d.+\-])(-?\d{1,3}|[一二两三四五六七八九]?十[一二三四五六七八九]?)(?![\d.]|万|千|百)"
)
RELATIVE_UP = re.compile(r"调高|调暖|升温|升高|加热一点|暖一点|(?:升|加)\s*[^，。]{1,5}度")
RELATIVE_DOWN = re.compile(r"调低|调凉|降温|降[低下]|凉一点|(?:降|减)\s*[^，。]{1,5}度")
COMFORT_FEELING = re.compile(r"(?:(?:后排|前排|主驾|副驾)(?:的)?|我|这边|车里|真的|太|真|好|有点|有些|很|挺|实在|感觉|觉得)*(冷|热)(?:了|啦|啊|呀|哦|诶|得很)*")
DELTA_AMOUNT = re.compile(r"(-?\d{1,2}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])\s*(?:摄氏)?度")
ABSOLUTE_REQUEST = re.compile(r"(?:调|升|降|设|改|整|弄)(?:整)?(?:到|至|成|为)|反话|想把我|冷死|热死")
TEMPERATURE_PROMPT = "你想调整哪个温区，调到多少度？"
ZONES = ("driver", "front_passenger", "front", "rear")
SEARCH_CATEGORIES = ("coffee", "charging", "restaurant")
CATEGORY_BY_KEYWORD = {
    "咖啡": "coffee", "咖啡店": "coffee", "咖啡馆": "coffee",
    "充电站": "charging", "餐厅": "restaurant", "饭店": "restaurant",
    "菜馆": "restaurant", "餐馆": "restaurant",
}
PARAMETERLESS_ACTIONS = ("trunk.open", "trunk.close", "door.lock", "door.unlock")

MANUAL_FRONT_DOOR = r"(?:主驾驶|副驾驶|主驾|副驾|驾驶位|驾驶座|左前|右前|前排|前)(?:的)?(?:车门|门)(?!锁)"
MANUAL_DOOR_VERB = r"(?:打开|开启|关闭|关上|关好|关掉|开|关)"
MANUAL_DOOR_OPERATION = re.compile(
    rf"{MANUAL_DOOR_VERB}(?:一下)?{MANUAL_FRONT_DOOR}|{MANUAL_FRONT_DOOR}(?:给我|帮我)?{MANUAL_DOOR_VERB}"
)

ADVICE_TOPIC = re.compile(r"攻略|日游|游玩|旅游|公园|景区|怎么逛|旅行|出行|自驾|休息站|停车|车里|坐车|用车|乘车|空调|晕车|续航|充电|儿童座椅|后排")
ADVICE_ASK = re.compile(r"攻略|怎么|如何|建议|安排|规划|有什么办法|有啥办法|注意什么|注意哪些|更舒服|更省力")
ADVICE_OUTSIDE = re.compile(r"前备箱|公司审批|审批报销|绕过|解除.{0,5}限制|关闭.{0,5}安全|强制开|订机票")
ADVICE_COMFORT = re.compile(r"头疼|头痛|不舒服|难受|老人|小孩|儿童|省力|晕车")
ADVICE_UNSUPPORTED = "当前专注于车控、导航与车辆手册服务，暂不提供外部攻略建议。"
ADDRESS_QUESTION = "要导航到哪个地址？"
GENERIC_ADDRESS = re.compile(
    r"(?:(?:我)?(?:想|要|准备))?(?:开始)?(?:导航)?(?:回|去|到|至)?(?:我(?:的)?|咱们(?:的)?)?(?P<place>家|公司)"
)
ADDRESS_DETAIL = re.compile(r"(?:我(?:的)?)?(?P<place>家|公司)(?:的地址)?(?:在|是|位于)(?P<address>.+)")
INLINE_ADDRESS_DETAIL = re.compile(r"(.+?)\s*(?=(?:我(?:的)?)?(?:家|公司)(?:的地址)?(?:在|是|位于))(.+)")

def invalid_plan() -> V2Error:
    return V2Error("invalid_plan", "云端规划格式无效，请重新描述。", 502)


def _climate(source: str, params: dict) -> Action:
    target, zone = params.get("target_temp"), params.get("zone")
    delta = params.get("delta_temp")
    if "delta_temp" in params:
        if type(delta) is not int or "target_temp" in params or zone not in ZONES or ABSOLUTE_REQUEST.search(source):
            return clarify(TEMPERATURE_PROMPT)
        feeling = COMFORT_FEELING.fullmatch(source)
        up = bool(RELATIVE_UP.search(source)) or bool(feeling and feeling[1] == "冷")
        down = bool(RELATIVE_DOWN.search(source)) or bool(feeling and feeling[1] == "热")
        amounts = {CN_NUMS.get(number, _parse_temp(number)) for number in DELTA_AMOUNT.findall(source)}
        if up == down or delta * (1 if up else -1) <= 0 or abs(delta) not in (amounts or {2}):
            return clarify(TEMPERATURE_PROMPT)
        return Action(intent="climate.set", params={"zone": zone, "delta_temp": delta})
    numbers = {_parse_temp(number) for number in TEMPERATURE_NUMBER.findall(source)}
    numbers.update(CLIMATE_MODES[mode.upper()] for mode in re.findall(r"(?<![A-Za-z])(?:LO|HI)(?![A-Za-z])", source, re.I))
    if type(target) is not int or target not in numbers or zone not in ZONES:
        return clarify(TEMPERATURE_PROMPT)
    # The shared vehicle handler validates the configured range before any write.
    return Action(intent="climate.set", params={"zone": zone, "target_temp": target})


def _name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = clean_spoken_text(value)
    return value if 0 < len(value) <= 35 and value.isprintable() else None


def resolve_address_clauses(clauses: list[tuple[str, Action | None]]) -> list[tuple[str, Action | None]]:
    resolved = []
    consumed = -1
    for i, (text, action) in enumerate(clauses):
        if i == consumed:
            continue
        if action and action.intent != "nav.start":
            resolved.append((text, action))
            continue
        request = text.rstrip("？?").strip()
        detail = None
        if not QUESTION.search(text) and (inline := INLINE_ADDRESS_DETAIL.fullmatch(request)):
            if GENERIC_ADDRESS.fullmatch(inline[1]):
                request = inline[1]
                detail = ADDRESS_DETAIL.fullmatch(inline[2])
        alias = GENERIC_ADDRESS.fullmatch(request)
        if not alias:
            resolved.append((text, action))
            continue
        if detail is None and i + 1 < len(clauses):
            next_text, next_action = clauses[i + 1]
            if next_action is None and not QUESTION.search(next_text):
                detail = ADDRESS_DETAIL.fullmatch(next_text)
                if detail and detail["place"] == alias["place"]:
                    consumed = i + 1
        address = _name(detail["address"]) if detail and detail["place"] == alias["place"] else None
        if address and not GENERIC_ADDRESS.fullmatch(address):
            resolved.append((text, Action(intent="nav.start", params={"destination": canonical_place(address)})))
        else:
            resolved.append((text, clarify(ADDRESS_QUESTION)))
    return resolved


def _navigation(source: str, intent: str, params: dict) -> Action:
    if intent == "nav.start":
        destination = _name(params.get("destination"))
        if GENERIC_ADDRESS.fullmatch(source.rstrip("？?").strip()) or (
            destination and GENERIC_ADDRESS.fullmatch(destination)
        ):
            return clarify(ADDRESS_QUESTION)
        if destination:
            return Action(intent=intent, params={"destination": canonical_place(destination)})
        return clarify("请说出要导航到的明确地点。")

    if intent == "nav.search_along_route":
        category, parking = params.get("category"), params.get("parking", "any")
        keyword = search_keyword(params.get("keyword"))
        if (keyword or category in SEARCH_CATEGORIES) and parking in ("any", "prefer"):
            fields = {"keyword": keyword} if keyword else {}
            # Use the original keyword for live search and preserve canonical sandbox candidates.
            category = CATEGORY_BY_KEYWORD.get(keyword) if keyword else category
            if category:
                fields["category"] = category
            return Action(intent=intent, params={
                **fields, "parking": parking, "query": source,
                "nearby": "沿途" not in source and "顺路" not in source,
            })
        return clarify("请说明要找的沿途地点类型。")

    name, ordinal = _name(params.get("name")), params.get("ordinal")
    if type(ordinal) is int and 1 <= ordinal <= 10 and params.get("name") is None:
        return Action(intent=intent, params={"ordinal": ordinal})
    if name and ordinal is None:
        return Action(intent=intent, params={"name": name})
    return clarify("请说出要加入路线的候选名称或序号。")


def _unsupported(label: str) -> Action:
    return Action(intent="unsupported", params={
        "message": f"暂不支持{label}（支持车控、导航、车书与模拟生态）。",
    })


def explicit_unsupported(source: str) -> Action | None:
    if MANUAL_DOOR_OPERATION.fullmatch(source.removeprefix("把").removeprefix("将").removesuffix("一下")):
        return _unsupported("语音操作手动前车门")
    if re.search(r"前备箱|公司审批|审批报销|订机票|[批审]报销", source):
        return _unsupported("该请求")
    return None


def is_advice_request(source: str) -> bool:
    return bool(ADVICE_ASK.search(source) and ADVICE_TOPIC.search(source) and not ADVICE_OUTSIDE.search(source)
            and not v2_manual.DOCUMENT.search(source)
            and (ADVICE_COMFORT.search(source) or not v2_manual.is_manual_question(source)))


def unsupported_advice() -> Action:
    return Action(intent="unsupported", params={"message": ADVICE_UNSUPPORTED})


def direct_advice_refusal(source: str) -> Action | None:
    if is_advice_request(source) and not ecosystem.WEATHER.search(source):
        return unsupported_advice()
    return None


def _validate_action(source: str, intent: str, params: dict) -> Action:
    if intent != "manual.query" and "前备箱" in source:
        return _unsupported("操作前备箱")
    if (intent.startswith(("door.", "sliding_door.", "trunk.")) or intent == "unsupported") and (
        MANUAL_DOOR_OPERATION.search(source)
    ):
        return _unsupported("语音操作手动前车门")
    if intent == "door.close":
        return generic_door_close(source) or clarify("请明确要关闭电动移门，还是关闭所有电动门和尾门。")
    if intent == "general.advice" or (intent == "unsupported" and params.get("label") == "外部攻略建议") or (
        is_advice_request(source) and (intent != "weather.query" or not ecosystem.WEATHER.search(source))
    ):
        return unsupported_advice()
    if intent in ecosystem.SOURCES:
        return ecosystem.validate(source, intent, params)
    match intent:
        case "clarify":
            if params.get("topic") == "destination":
                return clarify(ADDRESS_QUESTION)
            if params.get("topic") == "temperature":
                zone = params.get("zone")
                return ask_temperature(zone) if zone in ZONES else clarify(TEMPERATURE_PROMPT)
            return clarify()
        case "unsupported":
            label = params.get("label")
            label = _name(label) or "该请求"
            return _unsupported(label)
        case "manual.query":
            return Action(intent=intent, params={"question": source})
        case "climate.set":
            return _climate(source, params)
        case "sliding_door.open" | "sliding_door.close":
            side = params.get("side")
            if side in ("left", "right"):
                return Action(intent=intent, params={"side": side})
            return clarify("请选择左侧或右侧移门。")
        case "wiper.set":
            mode = params.get("mode")
            if mode in ("off", "low", "high"):
                return Action(intent=intent, params={"mode": mode})
            return clarify("请选择雨刮关闭、低速或高速。")
        case "nav.start" | "nav.search_along_route" | "nav.add_waypoint":
            return _navigation(source, intent, params)
        case "preference.parking":
            enabled = params.get("enabled")
            if type(enabled) is bool:
                return Action(intent=intent, params={"enabled": enabled})
            return clarify("请明确是保存还是清除停车偏好。")
        case _:
            if intent in PARAMETERLESS_ACTIONS:
                return Action(intent=intent)
            raise invalid_plan()


def _evidence_text(clause: str, item: dict) -> str:
    # An exact excerpt can scope temperature evidence in a multi-action fragment.
    # The Planner does not need to reproduce the connectors or supply excerpts.
    source = item.get("source")
    return source if isinstance(source, str) and source.strip() and source in clause else clause


def interpret(utterance: str, role: Role, unresolved: dict[int, str], climate: dict[str, int],
              candidate_names: list[str]) -> dict[int, list[Action]]:
    try:
        plan = model_client.get_model_client().plan_v2_intent(utterance, role, unresolved, climate, candidate_names)
    except model_client.ModelCallError as exc:
        raise V2Error(exc.code, str(exc), 502) from exc

    tasks = plan.get("tasks") if isinstance(plan, dict) else None
    if not isinstance(tasks, list) or len(tasks) > 4:
        raise invalid_plan()
    grouped: dict[int, list[Action]] = {number: [] for number in unresolved}
    for item in tasks:
        if not isinstance(item, dict):
            raise invalid_plan()
        clause_id = item.get("clause_id")
        if "clause_id" not in item and len(unresolved) == 1:
            clause_id = next(iter(unresolved))
        intent, params = item.get("intent"), item.get("params")
        if (type(clause_id) is not int or clause_id not in unresolved
                or not isinstance(intent, str) or not isinstance(params, dict)):
            raise invalid_plan()
        action = _validate_action(_evidence_text(unresolved[clause_id], item), intent, params)
        grouped[clause_id].append(action)
    return {number: actions or [clarify()] for number, actions in grouped.items()}
