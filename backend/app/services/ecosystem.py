"""Weather and local demonstration adapters for media and orders."""
import re
from sqlite3 import Connection

from ..core import config
from ..schemas.v2 import Action, Role, State, Task, V2Error
from . import amap
from .fast_intent import canonical_place, clean_spoken_text, clarify

SOURCES = {
    "media.play": "media_sandbox", "media.control": "media_sandbox",
    "weather.query": "weather_sandbox", "order.coffee": "order_sandbox",
}
MENU = {"冰美式": 18, "热美式": 18, "美式": 18, "拿铁": 22, "卡布奇诺": 24}
ORDER = re.compile(r"(?:点|买|来|订)(?:\s*[\d一二两三四五六七八九十]+)?\s*杯|(?:点|买|订)(?:一份|份)?(?:冰美式|热美式|美式|拿铁|卡布奇诺|咖啡)")
QUANTITY = re.compile(r"([\d一二两三四五六七八九十]+)\s*杯")
PLAY = re.compile(
    r"^(?:给我|想听|想放|播放|放|播|来)(?:一)?(?:首|点)?\s*(.{1,35})$"
)
MEDIA_REQUEST = re.compile(r"放首|播放|播首|放歌|放点|想听|想放|来(?:一)?首|音乐|歌曲|放一首")
WEATHER = re.compile(r"天气|会下雨|会不会下雨|有雨|要下雨|下雨吗")
CITY_WEATHER = re.compile(
    r"^(?:查(?:一下|下)?|看(?:一下|下)?)?\s*(?P<place>上海|北京|广州|深圳|杭州|南京|武汉|成都|重庆|天津|[一-鿿]{2,8}市)"
    r"(?:的)?(?:今天|现在|目前)?(?:的)?(?:天气|会下雨|有雨|要下雨|下雨吗)"
)
POI_WEATHER = re.compile(
    r"^(?:查(?:一下|下)?|看(?:一下|下)?|告诉我)?\s*(?P<place>[^，。？！?!]{1,35}?)(?:今天|现在|目前)?的天气"
)
MERCHANT_ALIASES = {"瑞星": "瑞幸", "瑞幸": "瑞幸", "星巴克": "星巴克", "库迪": "库迪"}
MERCHANT_PATTERN = re.compile("|".join(MERCHANT_ALIASES))
CONTROL = {
    "暂停": "pause", "暂停音乐": "pause", "暂停播放": "pause",
    "继续": "resume", "继续播放": "resume", "继续放": "resume",
}


def _coffee(source: str, merchant: object = None) -> Action:
    products = [item for item in MENU if item in source]
    if "冰美式" in products or "热美式" in products:
        products.remove("美式")
    if not products:
        return clarify("模拟菜单有冰美式、热美式、拿铁和卡布奇诺。想点哪一种？")
    if len(products) != 1:
        return clarify("每张模拟订单请选择一种饮品。")
    raw = QUANTITY.search(source)
    count = raw[1] if raw else "1"
    quantity = int(count) if count.isascii() and count.isdigit() else {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4}.get(count, 0)
    if not 1 <= quantity <= 4:
        return clarify("每张模拟订单支持 1 到 4 杯，请重新说明数量。")
    mentions = {MERCHANT_ALIASES[name] for name in MERCHANT_PATTERN.findall(source)}
    if len(mentions) > 1:
        return clarify("请明确一家模拟咖啡店。")
    proposed = MERCHANT_ALIASES.get(clean_spoken_text(merchant)) if isinstance(merchant, str) else None
    brand = proposed if proposed in mentions else next(iter(mentions), "模拟咖啡馆")
    return Action(intent="order.coffee", params={"product": products[0], "quantity": quantity, "merchant": brand})


def weather_action(source: str, place: object = None) -> Action | None:
    if not WEATHER.search(source):
        return None
    if "目的地" in source:
        return Action(intent="weather.query", params={"scope": "destination"})
    if not isinstance(place, str) or not place.strip():
        match = CITY_WEATHER.search(source) or POI_WEATHER.search(source)
        place = match["place"] if match else ""
        if place in {"今天", "现在", "目前", "当地"}:
            place = ""
    params = {"scope": "current"}
    if (name := canonical_place(place)) and len(name) <= 35 and name.isprintable():
        params["place"] = name
    return Action(intent="weather.query", params=params)


def _requests_coffee(source: str) -> bool:
    return bool(ORDER.search(source) and any(item in source for item in (*MENU, "咖啡"))
                and not re.search(r"怎么|如何|多少钱|价格|可以吗|是否|要不要|能不能|[吗么]$", source))


def recognize(source: str, *, offline: bool = False) -> Action | None:
    source = clean_spoken_text(source.strip().rstrip("？?"))
    if source in CONTROL:
        return Action(intent="media.control", params={"operation": CONTROL[source]})
    if (match := PLAY.fullmatch(source)) and MEDIA_REQUEST.search(source):
        if query := clean_spoken_text(match[1]):
            return Action(intent="media.play", params={"query": query})
    if _requests_coffee(source):
        if offline:
            # The spoken purchase is identifiable even when planning cannot run.
            return Action(intent="order.coffee")
        return _coffee(source)
    return weather_action(source)


def validate(source: str, intent: str, params: dict) -> Action:
    source = clean_spoken_text(source)
    if intent == "order.coffee":
        return (_coffee(source, params.get("merchant")) if _requests_coffee(source)
                else clarify("请明确要点哪种饮品。"))
    if intent == "weather.query" and (action := weather_action(source, params.get("place"))):
        return action
    if intent == "media.control":
        operation = CONTROL.get(source) or next((value for word, value in (("暂停", "pause"), ("继续", "resume")) if word in source), None)
        if operation and params.get("operation") == operation:
            return Action(intent=intent, params={"operation": operation})
    if intent == "media.play":
        raw = params.get("query")
        query = clean_spoken_text(raw) if isinstance(raw, str) else ""
        if query and len(query) <= 35 and query.isprintable() and re.search(r"放|播|想听|来(?:一)?首", source):
            return Action(intent=intent, params={"query": query})
    return clarify("请说明要播放的内容、媒体操作或天气范围。")


def check_order_access(role: Role, state: State) -> None:
    if role == "guest":
        raise V2Error("unauthorized", "请由主驾或后排发起模拟订单。", 403)
    if state.vehicle.motion != "parked":
        raise V2Error("vehicle_not_parked", "请驻车后查看或确认模拟订单。")


def preview_order(action: Action, role: Role, state: State) -> tuple[dict, str]:
    check_order_access(role, state)
    product = action.params["product"]
    quantity = action.params["quantity"]
    price = MENU[product]
    data = {
        "merchant": action.params["merchant"], "product": product, "quantity": quantity,
        "unit_price_yuan": price, "total_yuan": price * quantity, "status": "preview",
    }
    return data, f"{data['merchant']} · {product} × {quantity}，模拟价 ¥{data['total_yuan']}。确认后生成模拟未支付订单，系统不代扣款。"


def confirm_order(conn: Connection, task: Task, operation_id: str, role: Role, state: State) -> Task:
    check_order_access(role, state)
    if not task.data or (preview := task.data.get("order")) is None:
        raise V2Error("confirmation_invalid", "订单预览已失效，请重新发起。")
    order = {**preview, "status": "unpaid", "id": operation_id}
    conn.execute(
        "INSERT INTO v2_sandbox_orders (operation_id, merchant, product, quantity, total_yuan) VALUES (?, ?, ?, ?, ?)",
        (operation_id, order["merchant"], order["product"], order["quantity"], order["total_yuan"]),
    )
    return task.model_copy(update={
        "status": "success", "confirmation": None, "data": {"order": order},
        "message": "已生成模拟未支付订单，系统不代扣款。",
    })


def weather(task: Task, state: State, *, online: bool) -> Task:
    by_destination = task.action.params.get("scope") == "destination"
    destination = state.navigation.destination if by_destination else None
    if by_destination and destination is None:
        return task.model_copy(update={"message": "还没有目的地。请先告诉我要去哪。"})
    place = destination.name if destination else task.action.params.get("place", "上海")
    if online and config.AMAP_WEB_KEY:
        location = destination.address if destination and destination.address else place
        try:
            details = amap.live_weather(location)
        except amap.AmapUnavailable as error:
            raise V2Error("weather_unavailable", "暂时没查到高德实时天气，请稍后再试。", 503) from error
        source = "amap_weather"
        hint = "出门可以带把伞" if "雨" in details["condition"] else "这是当前实况"
    else:
        source = "weather_sandbox"
        condition, temp = ("小雨", 17) if by_destination else ("多云", 20)
        details = {"condition": condition, "temperature_c": temp}
        hint = "演示数据"
    message = f"{place}目前{details['condition']}，{details['temperature_c']}°C。{hint}。"
    return task.model_copy(update={
        "status": "success", "message": message, "execution_source": source,
        "data": {"weather": {"source": source, "place": place, "hint": hint, **details}},
    })


def run_media(conn: Connection, task: Task) -> Task:
    action = task.action
    current = conn.execute("SELECT title, playback FROM v2_sandbox_media WHERE id = 1").fetchone()
    if action.intent == "media.control" and current is None:
        return task.model_copy(update={"message": "还没有模拟播放内容，请先选一首歌。"})
    if action.intent == "media.play":
        title, playback = action.params["query"], "playing"
    else:
        title, playback = current["title"], "paused" if action.params["operation"] == "pause" else "playing"
    conn.execute(
        "INSERT INTO v2_sandbox_media (id, title, playback) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET title = excluded.title, playback = excluded.playback", (title, playback),
    )
    message = "模拟媒体已开始播放" if playback == "playing" else "模拟媒体已暂停"
    return task.model_copy(update={"status": "success", "message": f"{message} · {title}",
                                   "data": {"media": {"title": title, "playback": playback}}})
