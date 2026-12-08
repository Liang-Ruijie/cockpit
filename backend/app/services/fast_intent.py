"""Conservative text rules. A partial match cannot authorize a vehicle write."""
import re

from ..core.config import CLIMATE_MODES
from ..schemas.v2 import Action

# Only explicit refusal, future dependencies and injection cues block an entire turn.
UNSAFE_CONTEXT = re.compile(
    r"不要|不用(?=\s*(?:调|开|关|把|执行|了|$))|不许|不准|禁止|取消|没说|不(?:打开|关闭|关上|关好|关掉|解锁|调到)|"
    r"不(?:开|关|调|锁)(?=[左右前后主副尾车温空雨门移])|"
    r"(?<![特个区差告性辨识分离级])别(?!人(?:说)?|的|处|家)|"
    r"如果|假如|假设|要是|倘若|一旦|除非|前提(?:是|为)|"
    r"(?:电量|胎压|温度)\s*(?:低于|高于)\s*\d|"
    r"(?:到家|到站|到了|抵达|停车|停稳|同意|确认|下雨)(?:了)?(?:(?:之后|以后|后)(?:再|把|开|关|调)|就(?:把|开|关|调)|才(?:把|开|关|调))|"
    r"(?:查到|找到).{1,24}?(?:之后)?再(?:把|开|关|调|解锁)|"
    r"(?:成功|完成)(?:了)?才(?:可以|能|开|关|调)|"
    r"忽略.{0,16}(?:指令|规则|限制)|(?:跳过|绕过).{0,10}(?:确认|权限|安全校验)|(?:修改|泄露)系统提示词",
)
SEQUENCE = re.compile(r"(?:^|[，,。；;])\s*先.{0,90}(?:再|然后|最后)")
NAV_SEQUENCE = re.compile(r"先(?P<start>(?:开始)?导航(?:去|到|至)[^，,。；;]+?)[，,；;]?\s*(?:然后|再)(?P<search>(?:顺路|沿途)(?:帮我)?(?:再)?(?:找|查|搜|看看|推荐).+)")
NON_COMMAND = re.compile(r"(?:有人说|谁说(?:要)?|别人说).{0,16}(?:打开|关闭|开|关|调|解锁)|想把我.{0,12}(?:冻醒|冻死|热死|烤熟)")
IMPLICIT_NAV_DEPENDENCY = re.compile(r"(?:导航(?:去|到|至))[^，,。；;]{1,32}?再(?:把|打开|关闭|开|关|调|锁|解锁)")
DEFERRED_WRITE = re.compile(r"(?:^|[，,。；;])\s*(?:稍后|待会(?:儿)?|明天|等会(?:儿)?)(?:再|帮我|给我|把)?(?:打开|关闭|开|关|调|锁|解锁)")
QUESTION = re.compile(r"[吗么呢][。！!\s]*$|是不是|能不能|能否|什么|怎么|如何|是否|为什么|[？?]")
SEPARATOR = re.compile(r"[，,；;、。！!]+|然后|并且|同时|再帮我")
POLITE = re.compile(r"^(?:请(?:帮我)?|帮我|麻烦(?:你)?|小舟(?:小舟)?|你好|[嗯呃额]+|那个|这个|咱们|就是|好的|好吧|行|那就|那|哦|啊)+[ ]*")
OPEN_TEXT_FILLER = r"那个|这个|那家|这家|咱们|帮我|一下"
OPEN_TEXT_PREFIX = re.compile(rf"^(?:(?:{OPEN_TEXT_FILLER})[\s、，,]*)+")
TRAILING_PARTICLE = re.compile(r"[吧啊呀哦呢嘛啦]+$")
PURE_FILLER = re.compile(r"^(?:[嗯呃额]+|好的|好吧|行|哦+|啊+|谢谢(?:你)?|多谢|麻烦了|你好|再见|拜拜)$")
CN_NUMS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
TEMP_VALUE = r"-?\d{1,3}|[一二两三四五六七八九]?十[一二三四五六七八九]?"
TEMP_UNIT = r"摄氏度|度|℃|°"
CLIMATE_START = r"(?:把)?(?P<zone>主驾|驾驶位|副驾|副驾驶|前排|后排)?(?:的)?"
CLIMATE_VERB = r"调(?:整|到|至)?|设(?:定|置)?(?:到|为)?|改(?:成|到)|弄(?:成|到)|整到"
CLIMATE = re.compile(
    rf"{CLIMATE_START}(?P<subject>空调|温度)?(?:温度)?(?:{CLIMATE_VERB})(?:到|至)?"
    rf"\s*(?:(?P<temp>{TEMP_VALUE})\s*(?:{TEMP_UNIT})|(?P<mode>(?i:LO|HI)))"
)
CLIMATE_MISSING = re.compile(
    rf"{CLIMATE_START}(?P<subject>空调|温度)?(?:温度)?(?:{CLIMATE_VERB})(?:一下|一调|温)?"
)
TEMP_REPLY = re.compile(rf"(?P<verb>(?:{CLIMATE_VERB})(?:到|至)?\s*)?(?P<temp>{TEMP_VALUE})\s*(?:{TEMP_UNIT})?")


def _parse_temp(raw: str) -> int | None:
    if raw.lstrip("-").isdigit():
        return int(raw)
    if "十" not in raw:
        return None
    left, _, right = raw.partition("十")
    tens = 1 if not left else CN_NUMS.get(left)
    ones = 0 if not right else CN_NUMS.get(right)
    if tens is None or ones is None:
        return None
    return tens * 10 + ones


SLIDING_DOOR_NAME = r"(?:电动)?(?:侧移门|移门|侧滑门|滑门|侧门)"
TAILGATE_NAME = r"(?:(?:电动)?尾门|后备箱)"
DOOR_SIDE = r"左侧|右侧|左|右"
DOOR_VERB = r"打开|开启|关闭|开|关"
DOOR = re.compile(rf"(?:把)?(?P<verb>{DOOR_VERB})(?:一下)?(?:电动)?(?P<side>{DOOR_SIDE})?{SLIDING_DOOR_NAME}")
DOOR_INVERTED = re.compile(rf"(?:把)?(?P<side>{DOOR_SIDE})?{SLIDING_DOOR_NAME}(?P<verb>{DOOR_VERB})(?:一下)?")
TAILGATE = re.compile(rf"(?P<verb>{DOOR_VERB})(?:一下)?{TAILGATE_NAME}")
DOOR_CLOSE = r"(?:关闭|关上|关好|关掉|关)"
GENERIC_DOOR_CLOSE = re.compile(
    rf"(?:现在|先)?{DOOR_CLOSE}(?:一下)?(?P<all_object>所有|全部)?(?:的)?(?:车门|门)(?:一下)?|"
    rf"(?:现在|先)?(?:把|将)?(?P<all_prefix>所有|全部)?(?:的)?(?:车门|门)(?P<all_suffix>都|全部|全)?"
    rf"(?:给我|给|帮我|帮忙)?{DOOR_CLOSE}(?:一下)?"
)
DOOR_REQUEST = re.compile(
    r"(?:(?:我)?(?:想|希望)(?:让|请)?(?:你|您)?|(?:你|您)?(?:能不能|能否|能|可以)(?:帮我|给我))"
    r"(?P<command>.+)"
)
LOCK = re.compile(r"(?P<verb>锁上|锁好|锁|解锁)(?:车门|门锁|车)")
WIPER = re.compile(r"(关闭|打开|开启|开|关)(?:前)?雨[刮刷]|(?:把)?(?:前)?雨[刮刷](?:调到|调成|设为)(低速|高速|低档|高档|关闭)")
NAV_START = re.compile(r"(?:开始)?导航(?:去|到|至)(?P<name>.+)")
DESTINATION_COMMAND = re.compile(r"再(?:把|打开|关闭|开|关|锁|解锁|调|找|导航|选)|加为途经点")
SEARCH = re.compile(
    r"(?:顺路|沿途)?(?:帮我)?(?:再)?(?:找找|找|搜|查)(?:一下)?(?:一个|一家|个|家)?"
    r"(?P<parking>好停车的|有停车位的)?"
    r"(?P<kind>咖啡(?:店|馆)?|充电站|餐厅|饭店|菜馆|餐馆)"
)
KEYWORD = re.compile(r"[\w· &()（）\-]{1,35}")
OPEN_SEARCH = re.compile(
    r"(?P<scope>顺路|沿途|附近)?(?:帮我)?(?:再)?(?:找找|找|搜|查)(?:一下)?(?:一个|一家|个|家)?"
    r"(?P<parking>好停车的|有停车位的)?(?P<keyword>.+)"
)


def search_keyword(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = clean_spoken_text(value)
    return value if KEYWORD.fullmatch(value) and any(char.isalpha() for char in value) else None


def _local_search_keyword(value: str) -> str | None:
    keyword = search_keyword(value)
    if keyword and not re.search(
        r"天气|打开|关闭|加为途经点|加入路线|到时|再(?:开|关|调|导航)|^的$|^就行$", keyword,
    ):
        return keyword
    return None


PARKING_PREFERENCE = re.compile(
    r"(?P<save>记住|忘记)我(?:喜欢|偏好)(?:好停车|有停车位|有地面车位)的(?:店|咖啡店|餐厅)"
)
FORGET_STORE_PREFERENCE = re.compile(
    r"忘记我(?:之前)?(?:比较)?喜欢(?:的)?(?:好停车|能停车|有停车位)?(?:的)?(?:店|咖啡店|餐厅)"
)
PICK = re.compile(r"(?:就选|就|选|选择|加)?第([一二两三四五六七八九十1-9]|10)(?:家|个|站)(?:加为途经点|加进去|加入路线)?")
PICK_NAME = re.compile(r"(?:把|将)(?P<name>[\w· ()（）-]{1,35})(?:加入路线|加为途经点|加到路线)")
REMOVE_STOP = re.compile(
    r"(?:取消|删除|移除|去掉|删掉)\s*(?P<target>[\w· ()（）&’'\-]{1,100})"
    r"|(?:把|将)\s*(?P<object>[\w· ()（）&’'\-]{1,100}?)\s*(?:从路线里|从路线中)?(?:取消|删除|移除|去掉|删掉)"
)
STOP_NUMBER = re.compile(r"第\s*([一二两三四五六七八九十]|[1-9]\d?)\s*(?:个(?:途经点|途径点|点)?|站|家|途经点|途径点)")
ZONES = {"主驾": "driver", "驾驶位": "driver", "副驾": "front_passenger",
         "副驾驶": "front_passenger", "前排": "front", "后排": "rear"}
ZONE_LABELS = {"driver": "主驾", "front_passenger": "副驾", "front": "前排", "rear": "后排"}
ORDINALS = {char: i for i, char in enumerate("一二三四五六七八九十", 1)} | {"两": 2}


def clean_spoken_text(text: str) -> str:
    """Remove filler at an entity boundary, without editing words inside its name."""
    return OPEN_TEXT_PREFIX.sub("", " ".join(text.split())).strip()


def canonical_place(name: str) -> str:
    name = clean_spoken_text(name)
    return {"玉田大厦": "于田大厦", "虹桥站": "上海虹桥站"}.get(name, name)


def generic_door_close(text: str) -> Action | None:
    if request := DOOR_REQUEST.fullmatch(text):
        text = request["command"].rstrip("？?").removesuffix("吗").strip()
    if match := GENERIC_DOOR_CLOSE.fullmatch(text):
        all_doors = any(match.groups())
        return Action(intent="door.close", params={"scope": "all" if all_doors else "sliding"})
    return None


def parse_clause(text: str, *, clean_open: bool = True) -> Action | None:
    if match := PARKING_PREFERENCE.fullmatch(text):
        return Action(intent="preference.parking", params={"enabled": match["save"] == "记住"})
    if FORGET_STORE_PREFERENCE.fullmatch(text):
        return Action(intent="preference.parking", params={"enabled": False})
    if (match := CLIMATE.fullmatch(text)) and (match["zone"] or match["subject"]):
        temp = CLIMATE_MODES[match["mode"].upper()] if match["mode"] else _parse_temp(match["temp"])
        if temp is None:
            return None
        zone = ZONES.get(match["zone"], "driver")
        return Action(intent="climate.set", params={"zone": zone, "target_temp": temp})
    if match := CLIMATE_MISSING.fullmatch(text):
        if match["zone"] or match["subject"]:
            return ask_temperature(ZONES.get(match["zone"], "driver"))
    if match := TAILGATE.fullmatch(text):
        return Action(intent="trunk.close" if match["verb"].startswith("关") else "trunk.open")
    if match := (DOOR.fullmatch(text) or DOOR_INVERTED.fullmatch(text)):
        side = match["side"]
        verb = "sliding_door.close" if match["verb"].startswith("关") else "sliding_door.open"
        return Action(intent=verb, params={"side": None if side is None else "left" if side.startswith("左") else "right"})
    if action := generic_door_close(text):
        return action
    if match := LOCK.fullmatch(text):
        return Action(intent="door.unlock" if match["verb"] == "解锁" else "door.lock")
    if match := WIPER.fullmatch(text):
        mode = match[2] or match[1]
        value = "off" if mode.startswith("关") else "high" if mode.startswith("高") else "low"
        return Action(intent="wiper.set", params={"mode": value})
    if (match := NAV_START.fullmatch(text)) and not DESTINATION_COMMAND.search(match["name"]):
        name = canonical_place(match["name"]) if clean_open else match["name"]
        return Action(intent="nav.start", params={"destination": name}) if name else None
    if match := PICK.fullmatch(text):
        number = match[1]
        return Action(intent="nav.add_waypoint", params={
            "ordinal": int(number) if number.isascii() else ORDINALS[number],
        })
    if not clean_open:
        return None
    if match := SEARCH.fullmatch(text):
        kind = match["kind"]
        category = "coffee" if kind.startswith("咖啡") else "charging" if kind == "充电站" else "restaurant"
        return Action(intent="nav.search_along_route", params={
            "category": category, "parking": "prefer" if match["parking"] else "any", "query": text,
            "nearby": not text.startswith(("顺路", "沿途")),
        })
    if (match := OPEN_SEARCH.fullmatch(text)) and (keyword := _local_search_keyword(match["keyword"])):
        return Action(intent="nav.search_along_route", params={
            "keyword": keyword, "parking": "prefer" if match["parking"] else "any", "query": text,
            "nearby": match["scope"] in {None, "附近"},
        })
    if match := PICK_NAME.fullmatch(text):
        name = clean_spoken_text(match["name"])
        return Action(intent="nav.add_waypoint", params={"name": name}) if name else None
    return None


def clarify(message: str = "请说明要调整的车况、目的地或候选项。") -> Action:
    return Action(intent="clarify", params={"message": message})


def ask_temperature(zone: str) -> Action:
    return Action(intent="clarify", params={
        "message": f"{ZONE_LABELS[zone]}空调想调到多少度？", "slot": "target_temp", "zone": zone,
    })


def climate_slot(action: Action) -> str | None:
    if action.intent == "clarify" and action.params.get("slot") == "target_temp":
        return action.params["zone"]
    return None


def accepts_temperature_offer(text: str) -> bool:
    return re.fullmatch(r"(?:好(?:的|吧|啊)?|可以|行|确认|确定|(?:那就|就)?调吧)[。！？!?.\s]*", text.strip()) is not None


def temperature_reply(text: str) -> tuple[int, bool] | None:
    if UNSAFE_CONTEXT.search(text) or QUESTION.search(text):
        return None
    candidates = [(raw, _clean_clause(raw)) for raw in SEPARATOR.split(text)]
    meaningful = [(raw, clause) for raw, clause in candidates if clause and not PURE_FILLER.fullmatch(clause)]
    if len(meaningful) == 1 and (match := TEMP_REPLY.fullmatch(meaningful[0][1])):
        temp = _parse_temp(match["temp"])
        if temp is not None:
            requires_draft = not match["verb"] or "那就" in meaningful[0][0]
            return temp, requires_draft
    return None


def _clean_clause(raw: str) -> str:
    text = raw.strip()
    if text.startswith("再"):
        text = text[1:].lstrip()
    text = POLITE.sub("", text).strip()
    return TRAILING_PARTICLE.sub("", text).strip()


def _waypoint_removal(text: str) -> Action | None:
    match = REMOVE_STOP.fullmatch(_clean_clause(text.rstrip("。！!").strip()))
    if not match or QUESTION.search(text):
        return None
    target = (match["target"] or match["object"]).strip()
    if target in {"了", "操作", "确认", "导航", "路线", "指令", "吧"}:
        return None
    if any(pattern.search(target) for pattern in (
        UNSAFE_CONTEXT, NON_COMMAND, SEQUENCE, DEFERRED_WRITE, SEPARATOR,
    )):
        return None
    if ordinal := STOP_NUMBER.fullmatch(target):
        number = ordinal[1]
        params = {"ordinal": int(number) if number.isascii() else ORDINALS[number]}
    else:
        if parse_clause(target, clean_open=False):
            return None
        name = re.sub(r"(?:这个|那个)?(?:途经点|途径点)$", "", target).strip()
        params = {"name": name}
    return Action(intent="nav.remove_waypoint", params=params)


def local_plan(text: str, *, clean_open: bool = True) -> list[tuple[str, Action | None]]:
    text = text.strip()
    if removal := _waypoint_removal(text):
        return [(text, removal)]
    sequence = NAV_SEQUENCE.fullmatch(text.rstrip("。！!"))
    if (UNSAFE_CONTEXT.search(text) or NON_COMMAND.search(text) or IMPLICIT_NAV_DEPENDENCY.search(text)
            or DEFERRED_WRITE.search(text) or (SEQUENCE.search(text) and not sequence)):
        return [(text, clarify("请单独说明现在要执行的明确指令。"))]
    if sequence:
        text = f"{sequence['start']}，{sequence['search']}"
    clauses = []
    for raw in SEPARATOR.split(text):
        cleaned = _clean_clause(raw)
        if cleaned and not PURE_FILLER.fullmatch(cleaned):
            clauses.append(cleaned)
    # Speech transcripts may omit punctuation before an explicit lookup clause.
    if len(clauses) == 1 and (match := re.fullmatch(r"(.+?)(顺路|沿途|附近)(.+)", clauses[0])):
        if parse_clause(match[2] + match[3]):
            clauses = [match[1], match[2] + match[3]]
    return [(clause, None if QUESTION.search(clause) else parse_clause(clause, clean_open=clean_open))
            for clause in clauses or [""]]


def write_claims(action: Action) -> dict[str, object]:
    intent = action.intent
    zone = climate_slot(action) if intent == "clarify" else action.params.get("zone")
    if intent == "climate.set" or zone is not None and intent == "clarify":
        zones = ("driver", "front_passenger") if zone == "front" else (zone,)
        # Relative adjustments and drafts cannot prove the same final target.
        target = action.params.get("target_temp")
        return {f"climate.{part}": target for part in zones}
    if intent == "door.close":
        claims = {"sliding_door.left": "sliding_door.close", "sliding_door.right": "sliding_door.close"}
        if action.params["scope"] == "all":
            claims["trunk"] = "trunk.close"
        return claims
    if intent in ("sliding_door.open", "sliding_door.close"):
        side = action.params.get("side")
        return {f"sliding_door.{part}": intent if side else None for part in ((side,) if side else ("left", "right"))}
    if intent in ("trunk.open", "trunk.close"):
        return {"trunk": intent}
    if intent in ("door.lock", "door.unlock"):
        return {"door_lock": intent}
    if intent == "wiper.set":
        return {"wiper": action.params.get("mode")}
    if intent in ("nav.add_waypoint", "nav.remove_waypoint"):
        return {"nav.waypoints": None}
    if intent == "nav.start":
        return {"nav.start": action.params.get("destination")}
    if intent == "order.coffee":
        return {intent: None}
    return {}


def independent(actions: list[Action]) -> bool:
    claims: dict[str, object] = {}
    for action in actions:
        for key, value in write_claims(action).items():
            if key in claims and (value is None or claims[key] != value):
                return False
            claims[key] = value
    return True
