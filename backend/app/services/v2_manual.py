"""Evidence-grounded retrieval over curated entries from the official 大家9 manual."""
from dataclasses import dataclass
import re

from ..schemas.v2 import Task
from .fast_intent import QUESTION

SOURCE = "上汽大通《大家9产品使用手册》"
PDF = "https://www.saicmaxus.com/uploads/month_202612/files/20ab1fe8bbfaa350f2bc083eb9bc2ec8.pdf"
DOCUMENT = re.compile(r"说明书|产品使用手册|用户手册|手册|车书")
VEHICLE_TOPIC = re.compile(r"大家9|MIFA\s*9|这辆车|本车|侧移门|移门|侧滑门|滑门|尾门|后备箱|空调|温区|胎压|TPMS", re.I)
OTHER_MODEL = re.compile(r"大家[0-8]|MIFA\s*[0-8]|超混|SU\s*7|小米|特斯拉", re.I)
INTRO = re.compile(
    r"^(?:请问|我想问一下|我想知道|能告诉我|告诉我|上汽大通|大家9(?:纯电)?(?:的)?|"
    r"MIFA9(?:的)?|按(?:车书|手册|说明书)|(?:的)?(?:产品使用手册|用户手册|说明书|车书|手册)(?:里|中)?(?:说|上)?[：:，,]?)+",
    re.I,
)
HOW = r"(?:怎么|怎样|如何|要怎么|要如何)"
OPEN_CLOSE = r"(?:开关|打开|开启|关闭|开|关|操作|使用)"
MOVE_DOOR = r"(?:左右侧|左侧|右侧|双侧|左边|右边)?(?:的)?(?:电动)?(?:侧移门|移门|侧滑门|滑门)"
TAILGATE = r"(?:电动)?(?:尾门|后备箱)"
TIRES = r"(?:胎压(?:监测(?:系统)?)?(?:警告灯|报警灯|警示灯|灯|报警|告警|提示)|TPMS(?:警告灯|警报|灯)?)"


@dataclass(frozen=True)
class Entry:
    id: str
    query: str
    section: str
    pages: tuple[int, ...]
    answer: str

    def citation(self) -> dict:
        return {
            "id": self.id, "source": SOURCE, "chapter": "驾驶之前",
            "section": self.section, "pages": list(self.pages),
            "url": f"{PDF}#page={self.pages[0] + 8}",
        }


ENTRIES = (
    Entry(
        "sliding_door", rf"(?:{MOVE_DOOR}{HOW}{OPEN_CLOSE}|{HOW}{OPEN_CLOSE}{MOVE_DOOR})",
        "车门和锁 · 电动侧移门", (24,),
        "车辆解锁后，可用车外的侧移门把手开启电动侧移门。门完全打开后，再拉把手可以关闭。"
        "充电口小门打开时，左侧移门无法开启。",
    ),
    Entry(
        "tailgate", rf"(?:{TAILGATE}{HOW}{OPEN_CLOSE}|{HOW}{OPEN_CLOSE}{TAILGATE})",
        "车门和锁 · 电动尾门", (29,),
        "配备电动尾门的车辆解锁后，可按尾门外侧开关开启。尾门打开时，可按内侧开关关闭。"
        "尾门向上打开，操作前请确认后方留有空间。",
    ),
    Entry(
        "climate_range", r"(?:空调(?:的)?(?:设定)?温度(?:的)?(?:调节)?范围(?:是多少|是什么|是多少度)?|"
        r"空调(?:最低|最高)(?:能)?(?:调|设)到多少度)",
        "空调、暖风和通风 · 温度调节滑条", (123,),
        "空调数值温度可设为 18–32°C，另有 LO 和 HI 两个档位。",
    ),
    Entry(
        "rear_climate", rf"(?:后排(?:的)?(?:空调)?温度{HOW}(?:调|调节|设置)|"
        rf"后排(?:的)?空调{HOW}(?:调温|调温度|调节温度|调|设置)|"
        rf"{HOW}(?:调|调节|设置)后排(?:的)?(?:空调)?温度)",
        "空调、暖风和通风 · 后空调控制面板", (128, 129),
        "后空调控制面板上的温度加、减键可分别提高和降低后排设定温度。",
    ),
    Entry(
        "three_zone", rf"(?:(?:三温区(?:空调)?|空调(?:的)?三个温区)(?:{HOW}(?:调节|调|设置|用|使用|分区)|"
        r"是什么|是哪三个|是哪三处|有哪些温区|有哪三个温区|可以分别调|能分别调)?|"
        r"(?:主驾|驾驶员)(?:和|与|、)(?:副驾|副驾驶)(?:的)?(?:空调)?温度(?:可以|能)(?:分开|独立|分别)调(?:节)?)",
        "空调、暖风和通风 · 中控屏空调操作和显示界面", (126,),
        "中控屏提供主驾、副驾和后排的温度调节。开启 SYNC 时，副驾会跟随主驾温度。"
        "单独调节副驾温度会退出同步。",
    ),
    Entry(
        "tire_pressure", rf"(?:{TIRES}(?:亮了|亮起|亮|响了)?(?:是什么(?:意思)?|什么意思|怎么回事|"
        rf"代表什么|表示什么|为什么亮|说明什么|{HOW}提示)?|为什么{TIRES}(?:亮了|亮起|亮))",
        "组合仪表 · 胎压监测系统", (101,),
        "行驶中，胎压过低、过高、快速漏气或监测系统故障都可能触发黄色胎压警告灯。"
        "仪表会显示报警信息，并伴有声音提示。",
    ),
)


def is_manual_question(text: str) -> bool:
    return bool(DOCUMENT.search(text) or (
        VEHICLE_TOPIC.search(text) and (QUESTION.search(text) or text.strip() in {"三温区空调", "胎压报警"})
    ))


def answer(task: Task, question: str) -> Task:
    query = INTRO.sub("", re.sub(r"\s+", "", question)).strip("？?。！!，,")
    query = re.sub(r"(?:呢|吗|吧)$", "", query)
    if not OTHER_MODEL.search(question):
        for entry in ENTRIES:
            if re.fullmatch(entry.query, query, re.I):
                page_label = "、".join(str(page) for page in entry.pages)
                return task.model_copy(update={
                    "status": "success",
                    "message": f"{entry.answer} 来源：{SOURCE} · 驾驶之前 · {entry.section}（第 {page_label} 页）。",
                    "data": {"answer": entry.answer, "citations": [entry.citation()]},
                })
    return task.model_copy(update={
        "error_code": "manual_insufficient_evidence",
        "message": "现有大家9车书条目缺少支持这个问题的依据，无法确认。",
        "data": {"citations": []},
    })
