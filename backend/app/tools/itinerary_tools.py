"""行程和预算工具：检查模型交上来的逐日行程、缺的地方补上、算预算

行程正文不让模型自己写：模型只交结构化的数据，这里检查一遍，执行器再按数据拼出正文和预算表
"""
import re  # re：判断返程、抠时间都靠正则
from datetime import datetime, time, timedelta

from langchain.tools import tool, ToolRuntime  # tool 把函数包成工具；ToolRuntime 让工具读得到状态
from langchain_core.messages import ToolMessage  # 工具的回话，模型靠它知道结果
from langgraph.types import Command  # Command：工具用它直接改状态
from app.core.state import TravelState  # 状态结构，给类型提示用
from app.utils.logger import app_logger  # 全项目共用的日志对象
from typing import Annotated, Literal  # Annotated 给字符串类型挂校验规则
from pydantic import BaseModel, Field, ValidationError, ValidationInfo, model_validator  # pydantic 全家：定结构、配规则、拿校验上下文、做整体检查
from app.core.trip_schedule import _expected_legs, day_frames  # 算交通段和交通日时刻，都在时间表模块里

_FILL_MARK = "自由安排："
# ============== 多城天数下限 ==============

def _multi_city_day_floor_error(state) -> str | None:  # 目的地多、天数不够时的报错文字，够了返回 None
    """多城行程天数不够（少于 城市数 × 2）时返回拒绝的话，够了返回 None

    这条规则写在代码里，不靠提示词：天数不够就不让行程往下走。下限怎么算只看 trip_schedule.day_floor，
    目的地步的提醒用的也是它，两边说的天数不会对不上
    """
    _req = state.get("user_requirement") or {}  # 取需求
    from app.core.trip_schedule import day_floor  # 放函数里 import，避免循环导入
    # 城市按 selected_destination 算（交通段、住宿站都按它）。表单只写了一个城市、到目的地步才改成多城时，
    # 只看 user_requirement.destination 就会漏掉
    cities, need = day_floor(_req.get("departure_city") or "",
                             # 目的地优先用选定的
                             state.get("selected_destination") or _req.get("destination") or "")
    if need and int(_req.get("travel_days") or 0) < need:  # 有下限，而且天数不够
        return (f"❌ 您选择了 {len(cities)} 个目的地，至少需要 {need} 天（目的地数 × 2），"  # 告诉模型至少要几天
                # 提示语接上一行，给出两个办法
                f"当前需求无法生成完整报告。请将旅行天数调整为 {need} 天及以上，或减少目的地。")
    return None  # 天数够


# ============== 逐日行程的数据结构（Pydantic） ==============
_SLOT_KEYS = ("morning", "noon", "afternoon", "evening")  # _SLOT_KEYS 存


_SLOT_LABELS = {"morning": "上午", "noon": "中午", "afternoon": "下午", "evening": "晚上"}  # 时段的中文名，报错和提示语都用它


# 末日返程怎么认（三条满足一条就算）：
#   1. 写了"返程/回程"，或"返回/回到"后面跟的不是酒店、住处、市区这类本地的地方
#   2. "回/返回/回到/抵达/到达 + 出发城市"，比如"乘城际列车回北京"
#   3. 写了已确认的返程车次号，比如"C2602"
# 以前只认"返程/返回/回程"三个词："乘 C2602 回北京"认不出来，系统又补一条返程，末日出现两次返程；
#   "晚上返回酒店休息"反倒被当成了返程
_RETURN_WORD_RE = re.compile(r"返程|回程|(?:返回|回到)(?!酒店|住处|民宿|宾馆|旅馆|客栈|房间|市区|市中心|景区)")

# 车次文字开头的车次号和出发时刻："C2602 10:05-10:40 二等座54.5元"、"CA1501 08:00-10:10 …"。
# 自驾的文字是"自驾 1213km 12:00"（12:00 是耗时），开头不是车次号，不会被当成出发时刻
_LEG_HEAD_RE = re.compile(r"^\s*([A-Z0-9]{1,2}\d{1,5})\s+(\d{1,2}):(\d{2})")


def _is_return_item(text: str, home: str = "", code: str = "") -> bool:  # 判断这一条是不是返程安排
    """这一条是不是返程。home：出发城市；code：已确认的返程车次号（没有就空着）"""
    if code and code in text:  # 写了返程那趟车的车次
        return True  # 一定是
    if home and re.search(rf"(?:返回|回到|回|抵达|到达)\s*{re.escape(home)}", text):  # 写了回到出发地，也算
        return True  # 也是
    return bool(_RETURN_WORD_RE.search(text))  # 其余看有没有"返程、回程"这些词


def _return_slot(day: dict, home: str = "", code: str = "") -> int | None:  # 返程写在哪个时段，没写返回 None
    """末日的返程写在第几个时段（0 上午、1 中午、2 下午、3 晚上），没写返程返回 None"""
    for i, key in enumerate(_SLOT_KEYS):  # 从上午到晚上挨个看
        if any(_is_return_item(_activity_text(x), home, code) for x in (day.get(key) or [])):  # 这个时段有一条是返程
            return i  # 返回时段序号
    return None  # 都没有


def _slot_of_leg(leg_text: str) -> int:  # 按班次的发车钟点算时段
    """返程班次几点出发就放哪个时段：11 点前上午、14 点前中午、18 点前下午，其余和看不出时间的放晚上"""
    m = _LEG_HEAD_RE.match(leg_text or "")  # 从开头抠出车次和时间
    if not m:  # 抠不出来
        return 3  # 按晚上算，放在最后最稳妥
    hour = int(m.group(2))  # 取小时
    return 0 if hour < 11 else 1 if hour < 14 else 2 if hour < 18 else 3  # 和时间表模块一样的划分：上午、中午、下午、晚上


# ============== 交通日：按已确认班次的出发、到达时刻排时段 ==============
# 以前代码不知道交通日几点走、几点到：提示词让模型"上午先写城际交通"，18:04 的车被写在上午，
# 中午、下午再按目的地城市补上"自由安排"（人其实还在出发地）；返程 09:57 的车被写在晚上，前面照样排了一整天。
# 现在交通日由代码按班次时刻定：哪个时段放班次、哪些时段在路上必须空着、哪些可以空着、哪些要在哪座城安排

_ITEM_CLOCK_RE = re.compile(r"^\s*(\d{1,2})[:：](\d{2})")  # 从条目开头抠"09:30"这种时间
_TRAVEL_VERB_RE = re.compile(r"乘|坐|搭|出发|前往|返程|回程|抵达|到达|回")  # 这些字说明这一条在讲坐车、出发
_SLOT_BOUNDS = ((time(0), time(11)), (time(11), time(14)), (time(14), time(18)), (time(18), time.max))


def _clean_items(value) -> list[str]:  # 把模型写的时段内容整理成干净的字符串列表
    """一个时段的条目整理成文字列表：嵌套一层的列表摊开，空的、不是文字的丢掉

    以前直接 str(x)：模型传了个空列表，就变成一条"[]"，再被补长成"[]（建议停留 1~2 小时，按现场情况调整）"显示给用户
    """
    out: list[str] = []  # 结果放这
    for x in value if isinstance(value, list) else ([value] if value else []):  # 可能是列表、单个字符串或空，统一按列表遍历
        for y in (x if isinstance(x, list) else [x]):  # 列表里还可能套列表，再摊平一层
            if isinstance(y, str) and y.strip():  # 只要非空字符串
                out.append(y.strip())  # 去掉首尾空白再放进去
    return out  # 交回干净的列表


def _activity_text(value) -> str:
    """把结构化活动或历史字符串转成给人看的文字。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, BaseModel):
        value = value.model_dump()
    if not isinstance(value, dict):
        return ""
    start, end = str(value.get("start_time") or "").strip(), str(value.get("end_time") or "").strip()
    clock = f"{start}-{end}" if start and end and end != start else start
    title, content = str(value.get("title") or "").strip(), str(value.get("content") or "").strip()
    if title and title not in content:
        content = f"「{title}」{content}"
    return " ".join(x for x in (clock, content or title) if x).strip()


def _infer_activity_type(text: str) -> str:
    if _TRAVEL_VERB_RE.search(text) and re.search(r"高铁|火车|航班|飞机|自驾|车次|返程|回程", text):
        return "transfer"
    if re.search(r"早餐|午餐|晚餐|餐厅|小吃|人均|用餐", text):
        return "meal"
    if re.search(r"酒店|民宿|入住|退房|住处|休息", text):
        return "hotel"
    if text.startswith(_FILL_MARK) or re.search(r"自由活动|自由安排", text):
        return "free_time"
    return "attraction"


def _activity_dict(value, *, default_city: str = "", activity_type: str = "") -> dict | None:
    """兼容旧字符串，并统一成 Activity 字典。"""
    if isinstance(value, BaseModel):
        value = value.model_dump()
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        mark = re.search(r"「([^「」]+)」", raw)
        return {"start_time": _item_clock(raw), "end_time": "", "city": default_city,
                "type": activity_type or _infer_activity_type(raw),
                "title": mark.group(1).strip() if mark else "", "content": raw}
    if not isinstance(value, dict):
        return None
    raw = str(value.get("content") or value.get("title") or "").strip()
    if not raw:
        return None
    out = {"start_time": str(value.get("start_time") or _item_clock(raw)).strip(),
           "end_time": str(value.get("end_time") or "").strip(),
           "city": str(value.get("city") or default_city).strip(),
           "type": str(value.get("type") or activity_type or _infer_activity_type(raw)).strip(),
           "title": str(value.get("title") or "").strip(), "content": raw}
    for key in ("segment_id", "departure_at", "arrival_at"):
        if value.get(key):
            out[key] = str(value[key])
    return out


def _clean_activities(value, default_city: str = "") -> list[dict]:
    out: list[dict] = []
    for x in value if isinstance(value, list) else ([value] if value else []):
        for y in (x if isinstance(x, list) else [x]):
            item = _activity_dict(y, default_city=default_city)
            if item:
                out.append(item)
    return out


def _item_clock(text: str) -> str:  # 取条目开头的时间，统一成两位数小时
    """条目开头写的时刻，"9:00 外滩" → "09:00"；没写返回空字符串"""
    m = _ITEM_CLOCK_RE.match(text or "")  # 从开头抠时间
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else ""  # 抠到就格式化，抠不到返回空串


def _mentions_leg(text: str, code: str) -> bool:  # 这一条是不是在讲坐这趟车：既有车次，又有坐车动词
    """这一条是不是在写这趟车 / 这班飞机：有车次号，还有乘车的动作（"G60科创走廊店"这种酒店名不算）"""
    # 车次前后不能再接字母数字，免得 G4 匹配到 G40
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![0-9])", text or "")) \
        and bool(_TRAVEL_VERB_RE.search(text or ""))


def _leg_item(leg: dict) -> dict:  # 交通条目由代码写，模型写的不算数
    """由已确认班次生成唯一的结构化交通活动。"""
    rest = f"，{leg['rest']}" if leg.get("rest") else ""  # 车次后面的座位票价，有就接上
    return {"start_time": leg["dep"], "end_time": leg["arr"], "city": leg["from"], "type": "transfer",
            "title": f"{leg['code']} {leg['from']}→{leg['to']}",
            "content": f"乘「{leg['code']} {leg['from']}→{leg['to']}」出发，{leg['arr']} 到达{leg['to']}{rest}",
            "segment_id": leg.get("segment_id", ""), "departure_at": leg.get("departure_at", ""),
            "arrival_at": leg.get("arrival_at", "")}


def _parse_dt(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or ""))
    except (TypeError, ValueError):
        return None


def _frame_date(legs: list[dict]):
    for leg in legs:
        raw = leg.get("frame_date") or str(leg.get("departure_at") or "")[:10]
        try:
            return datetime.fromisoformat(str(raw)).date()
        except ValueError:
            continue
    return None


def _slot_datetimes(day, index: int, tz) -> tuple[datetime, datetime]:
    start_clock, end_clock = _SLOT_BOUNDS[index]
    start = datetime.combine(day, start_clock, tzinfo=tz)
    end = (datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz) if index == 3
           else datetime.combine(day, end_clock, tzinfo=tz))
    return start, end


def _slot_plan(legs: list[dict], home: str) -> dict:  # 算交通日每个时段要写什么：req 必写、opt 可写、empty 留空
    """有班次的那一天，四个时段各怎么处理

    need[i]：req 要有安排 / opt 可以空着（从家出发之前，人还在家）/ empty 必须空着（在车上，或已经返程）；
    city[i]：这个时段人在哪座城（代码补位时用）；fixed[i]：这个时段要放的班次
    """
    need, city, fixed = ["req"] * 4, [""] * 4, {i: [] for i in range(4)}
    day = _frame_date(legs)
    parsed = [(leg, _parse_dt(leg.get("departure_at")), _parse_dt(leg.get("arrival_at"))) for leg in legs]
    parsed = [(leg, dep, arr) for leg, dep, arr in parsed if dep and arr]
    if not day or not parsed:  # 旧 checkpoint 没有完整日期时仍可显示
        for leg in legs:
            a, b = int(leg.get("dep_slot", 3)), max(int(leg.get("arr_slot", 3)), int(leg.get("dep_slot", 3)))
            fixed[a].append(leg)
            city[a] = str(leg.get("from") or "")
            for s in range(a + 1, b):
                need[s] = "empty"
            for s in range(b, 4):
                city[s] = str(leg.get("to") or "")
        return {"need": need, "city": city, "fixed": fixed}
    tz = parsed[0][1].tzinfo
    for i in range(4):
        start, end = _slot_datetimes(day, i, tz)
        fixed[i] = [leg for leg, dep, _ in parsed if start <= dep < end]
        covering = [(leg, dep, arr) for leg, dep, arr in parsed if dep < end and arr > start]
        returned = any(home and leg.get("to") == home and dep <= start for leg, dep, _ in parsed)
        if returned or any(dep <= start and arr >= end for _, dep, arr in parsed):
            need[i] = "empty"
        elif covering or fixed[i]:
            need[i] = "opt"
        arrived = [(arr, str(leg.get("to") or "")) for leg, _, arr in parsed if arr <= start]
        upcoming = [(dep, str(leg.get("from") or "")) for leg, dep, _ in parsed if dep > start]
        city[i] = (max(arrived, key=lambda x: x[0])[1] if arrived else
                   min(upcoming, key=lambda x: x[0])[1] if upcoming else str(parsed[-1][0].get("to") or ""))
        if returned:
            city[i] = home
    return {"need": need, "city": city, "fixed": fixed}


def _activity_interval(item: dict, day, slot_index: int, tz) -> tuple[datetime, datetime]:
    slot_start, slot_end = _slot_datetimes(day, slot_index, tz)
    try:
        start = datetime.combine(day, time.fromisoformat(str(item.get("start_time") or "")), tzinfo=tz)
    except ValueError:
        start = slot_start
    try:
        end = datetime.combine(day, time.fromisoformat(str(item.get("end_time") or "")), tzinfo=tz)
        if end < start:
            end += timedelta(days=1)
    except ValueError:
        end = min(start + timedelta(minutes=30), slot_end)
    return start, max(start, end)


def _activity_conflicts(item: dict, legs: list[dict], slot_index: int, home: str) -> bool:
    day = _frame_date(legs)
    parsed = [(leg, _parse_dt(leg.get("departure_at")), _parse_dt(leg.get("arrival_at"))) for leg in legs]
    parsed = [(leg, dep, arr) for leg, dep, arr in parsed if dep and arr]
    if not day or not parsed:
        return False
    start, end = _activity_interval(item, day, slot_index, parsed[0][1].tzinfo)
    city = str(item.get("city") or "")
    for leg, dep, arr in parsed:
        if home and leg.get("to") == home and start >= dep:
            return True
        if start < arr and end > dep:
            return True
        if city and start < dep and city == leg.get("to") and city != leg.get("from"):
            return True
        if city and start >= arr and city == leg.get("from") and city != leg.get("to"):
            return True
    return False


def _apply_frames(days: list, frames: dict, home: str) -> tuple[list, list[str]]:  # 按交通日的时刻修正行程：班次放对时段，不合理的删掉
    """交通日先由代码整理一遍（在检查之前）：

    - 模型写的班次条目一律拿掉，换成代码按已确认班次写的那条，放进出发时刻所在的时段；
    - 必须空着的时段清空；出发那个时段里写在出发时刻之后的、到达那个时段里写在到达时刻之前的删掉（人在车上）；
    - 时段里条目按开头的时刻排好，没写时刻的排在后面（"入住酒店"跟在到达之后）
    """
    fixes: list[str] = []  # 记下改了什么
    out: list = []  # 修好的每一天
    for raw in days or []:  # 一天天看
        try:  # day 字段可能乱写，先兜着
            n = int(raw.get("day") or 0) if isinstance(raw, dict) else 0  # 取第几天
        except (TypeError, ValueError):  # 转不了整数
            n = 0  # 按 0 算
        legs = (frames or {}).get(n)  # 这一天有没有交通
        if not legs:  # 没有交通
            out.append(raw)  # 原样留下
            continue  # 看下一天
        plan, d = _slot_plan(legs, home), dict(raw)  # 算出时段要求，复制一份再改
        unique_legs = list({leg.get("segment_id") or leg.get("code"): leg for leg in legs}.values())
        d.update(day_type="transfer", origin_city=unique_legs[0].get("from", ""),
                 destination_city=unique_legs[-1].get("to", ""),
                 transport_segment_ids=[str(x.get("segment_id")) for x in unique_legs if x.get("segment_id")],
                 transport_windows=unique_legs,
                 slot_states={key: plan["need"][i] for i, key in enumerate(_SLOT_KEYS)})
        for i, key in enumerate(_SLOT_KEYS):  # 四个时段挨个看
            items = _clean_activities(d.get(key), plan["city"][i] or str(d.get("city") or ""))
            model_transfer = [x for x in items if x.get("type") == "transfer" or any(
                _mentions_leg(_activity_text(x), leg["code"]) for leg in unique_legs)]
            items = [x for x in items if x not in model_transfer]
            drop = items if plan["need"][i] == "empty" else [x for x in items if _activity_conflicts(x, legs, i, home)]
            if drop:  # 有要删的
                fixes.append(f"删第 {n} 天{_SLOT_LABELS[key]} {len(drop)} 条（那时已经在路上或已经返程）")
            if model_transfer:
                fixes.append(f"删第 {n} 天{_SLOT_LABELS[key]} {len(model_transfer)} 条模型交通描述（班次由代码生成）")
            items = [x for x in items if x not in drop]
            if plan["fixed"][i]:  # 这个时段有班次
                items += [_leg_item(leg) for leg in plan["fixed"][i]]
            items.sort(key=lambda x: str(x.get("start_time") or "99:99"))
            d[key] = items  # 写回这个时段
        out.append(d)  # 这一天修完了
    return out, fixes  # 交回修好的行程和改动记录


def frame_prompt_lines(frames: dict, home: str) -> list[str]:  # 把时段要求翻成人话，放进提示词给模型看
    """给模型看的交通日安排（提示词里列出来），和 _apply_frames、ItineraryBody 检查用的是同一套规则"""
    # 三种要求对应的说法
    words = {"req": "写具体安排", "opt": "人还在家，可以不写", "empty": "在路上或已经返程，空着"}
    lines = []  # 每个交通日一行
    for n in sorted(frames or {}):  # 按天排序
        plan = _slot_plan(frames[n], home)  # 算这天的时段要求
        # 这天坐哪趟车、几点到
        unique = list({x.get("segment_id") or x.get("code"): x for x in frames[n]}.values())
        legs = "；".join(f"{x.get('departure_at') or x['dep']} 从{x['from']}乘 {x['code']} 出发，"
                         f"{x.get('arrival_at') or x['arr']} 到{x['to']}" for x in unique)
        parts = []  # 四个时段的说法
        for i, key in enumerate(_SLOT_KEYS):  # 四个时段挨个看
            # 必写的时段要说明人在哪座城
            where = f"在{plan['city'][i]}" if plan["need"][i] == "req" and plan["city"][i] else ""
            ride = "有这趟车，" if plan["fixed"][i] else ""  # 这个时段有班次，提一句
            parts.append(f"{_SLOT_LABELS[key]}{ride}{where}{words[plan['need'][i]]}")  # 拼成"下午有这趟车，在杭州写具体安排"
        # 一天一行，并提醒模型班次不用写
        lines.append(f"第 {n} 天（{legs}）：{'；'.join(parts)}。班次那一条系统会自动写，你不要写")
    return lines  # 交回这些行


def observe_item_chars(days: list) -> None:  # 记录每条的字数，看模型写得够不够具体
    """把模型写的每条行程的字数记进指标（代码写的班次条目、补位的"自由安排"不算）"""
    from app.core.metrics import ITINERARY_ITEM_CHARS  # 放函数里 import，一 import 就注册指标
    for d in days or []:  # 每一天
        if not isinstance(d, dict):  # 防止模型传了奇怪的东西
            continue  # 跳过
        for key in _SLOT_KEYS:  # 每个时段
            for x in _clean_activities(d.get(key)):  # 每一条
                text_value = _activity_text(x)
                if not text_value.startswith(_FILL_MARK) and x.get("type") != "transfer":
                    ITINERARY_ITEM_CHARS.observe(len(text_value))


# 每条写到这么多字才算写得具体。少于它的，本轮第一次提交时列出来退回模型重写；第二次照收，不拿套话补长
_RICH_MIN_CHARS = 50


def _short_items(days: list) -> list[str]:  # 挑出写得太短的条目，第一次提交时退回
    """模型写得太短的条目（代码写的班次条目、补位的\"自由安排\"不算），写成\"第 2 天下午「16:00 整理行李准备返程」12 字\" """
    out: list[str] = []  # 结果放这
    for d in days or []:  # 每一天
        if not isinstance(d, dict):  # 防止模型传了奇怪的东西
            continue  # 跳过
        for key in _SLOT_KEYS:  # 每个时段
            for x in _clean_activities(d.get(key)):  # 每一条
                text_value = _activity_text(x)
                # 太短，而且不是补位和班次
                if len(text_value) < _RICH_MIN_CHARS and not text_value.startswith(_FILL_MARK) and x.get("type") != "transfer":
                    out.append(f"第 {d.get('day')} 天{_SLOT_LABELS[key]}「{text_value}」{len(text_value)} 字")
    return out  # 交回太短的条目


def _rewrite_days(gaps: list[str], short: list[str]) -> set[int]:  # 只重写有问题的那几天
    """从"补第 3 天上午"/"第 2 天下午…"这些提示里认出是哪一天"""
    days: set[int] = set()
    for text in list(gaps or []) + list(short or []):
        found = re.search(r"第\s*(\d+)\s*天", str(text))
        if found:
            days.add(int(found.group(1)))
    return days


def _merge_day_draft(draft: list, submitted: list) -> list:  # 底稿 + 这次补交的天
    """按 day 号合并：这次交的覆盖同一天，没交的沿用底稿"""
    by_day: dict[int, dict] = {}
    for item in list(draft or []) + list(submitted or []):
        if not isinstance(item, dict):
            continue
        try:
            day_no = int(item.get("day"))
        except (TypeError, ValueError):
            continue
        by_day[day_no] = item
    return [by_day[key] for key in sorted(by_day)]


def _ask_rewrite(runtime, need: int, gaps: list[str], short: list[str],  # 第一次提交不够好就退回：只回话，不改状态
                 off: list[dict] | None = None, cities: list[str] | None = None,
                 *, draft: list | None = None) -> Command:  # draft：这次交上来的底稿，留给下次合并
    """本轮第一次提交没写够：只让模型重交有问题的那几天，其它天用底稿保留

    以前缺第 3 天上午也要把 4 天整份重交，多花 2–3 分钟；现在只补第 3 天。
    """
    from app.core.metrics import ITINERARY_REWRITE_ASKS  # 放函数里 import
    for reason, items in (("gaps", gaps), ("short", short), ("off_route", off)):  # 三种退回原因各记一次指标
        if items:  # 这一类有问题
            ITINERARY_REWRITE_ASKS.labels(reason).inc()  # 记指标
    days_to_fix = _rewrite_days(gaps, short)  # 哪几天有问题
    parts = []  # 退回理由的每一段
    if off:  # 写到了路线外的城市
        where = "；".join(f"第 {x['day']} 天应该在{cities[x['day'] - 1]}" for x in off)  # 说清楚每天应该在哪
        # 只确认了这几座城的车票和酒店
        parts.append(f"- 写到了路线以外的城市。这趟只确认了{'、'.join(dict.fromkeys(cities))}的车票和酒店，别的城市不能安排，"
                     # 后面带个标记，执行器靠它告诉用户
                     f"也不要写去那里的行程：{where}。{_OFF_ROUTE_MARK}{_off_route_names(off)}。")
    if gaps:  # 有没安排的时段
        # 列出来
        parts.append(f"- 没有安排的时段：{'、'.join(g.removeprefix('补') for g in gaps)}（交通日按提示词里的交通日安排写）")
    if short:  # 有太短的条目
        # 告诉模型每条要写什么
        parts.append(f"- 写得太短的条目（每条要写到 60~120 字：去哪、怎么过去、看什么或吃什么、门票或人均、待多久、要注意什么）：\n  "
                     # 最多列 12 条，多的只说还有几条
                     + "\n  ".join(short[:12]) + (f"\n  ……还有 {len(short) - 12} 条" if len(short) > 12 else ""))
    if days_to_fix:  # 能定位到具体哪几天
        ask = (f"这次只需要重新提交第 {'、'.join(str(d) for d in sorted(days_to_fix))} 天"
               f"（每天四个时段写全），其它天系统已保留，不用重交；只提交数据，不要输出正文。")
    else:  # 定位不到就退回全部（兜底）
        ask = "请改好后重新调用本工具提交全部天数，只提交数据，不要输出正文。"
    app_logger.warning(f"⚠️ 行程第一次提交退回重写：缺 {len(gaps)} 处、太短 {len(short)} 条"  # 记一条
                       + (f"、路线外 {_off_route_names(off)}" if off else "")  # 有路线外的城市也记上
                       + (f"；只重交第 {sorted(days_to_fix)} 天" if days_to_fix else ""))  # 记下范围
    update: dict = {"messages": [ToolMessage(  # 只写 messages（+ 底稿），状态一点不动
        content=(f"行程还要改一下再交（全程 {need} 天）：\n" + "\n".join(parts) + "\n" + ask),  # 拼成一段话
        tool_call_id=runtime.tool_call_id)]}  # 对应这次工具调用
    if draft:  # 留一份底稿，下次只补交几天时合并
        update["itinerary_draft"] = draft
    return Command(update=update)


def _submitted_before(state) -> bool:  # 这一轮是不是已经提交过一次行程
    """这一轮（最近一条用户消息之后）是不是已经交过一次行程（不管成没成功）"""
    for m in reversed((state or {}).get("messages") or []):  # 从最新的消息往回看
        if getattr(m, "type", None) == "human":  # 遇到用户说话还没找到
            return False  # 就是第一次
        # 找到提交工具的回话
        if getattr(m, "type", None) == "tool" and getattr(m, "name", "") == "submit_itinerary_body_tool":
            return True  # 提交过了
    return False  # 都没有


_ITEM_MIN_CHARS = 15  # 一条至少这么多字，低于它就是敷衍


PlanItem = Annotated[str, Field(min_length=1)]  # 校验规则挂在类型上：字符串不能是空的


class ActivityPlan(BaseModel):
    """一个具有明确时间、城市和类型的活动；mode=before 兼容历史字符串。"""
    start_time: str = Field(default="", description="开始时间 HH:MM")
    end_time: str = Field(default="", description="结束时间 HH:MM")
    city: str = Field(default="", description="活动实际发生城市")
    type: Literal["attraction", "meal", "hotel", "transfer", "free_time"] = "attraction"
    title: str = Field(default="", description="景点、餐厅、酒店或交通标题")
    content: str = Field(min_length=1, description="给用户看的具体安排")
    segment_id: str = ""
    departure_at: str = ""
    arrival_at: str = ""

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, value):
        return _activity_dict(value) or value


class DayPlan(BaseModel):  # 一天的行程结构：模型按这个填
    """一天的行程：上午、中午、下午、晚上四个时段，再加几条当天的小贴士"""
    day: int = Field(ge=1, description="第几天（从1开始，连续覆盖1~旅行天数）")  # 第几天，必须大于等于 1
    city: str = Field(default="", description="当天所在城市，如“重庆”")  # 当天在哪座城
    day_type: Literal["stay", "transfer"] = "stay"
    origin_city: str = ""
    destination_city: str = ""
    transport_segment_ids: list[str] = Field(default_factory=list)
    transport_windows: list[dict] = Field(default_factory=list)
    slot_states: dict[str, Literal["req", "opt", "empty"]] = Field(default_factory=dict)
    # 时段"至少 1 条"不写在字段上：末日返程之后的时段可以空着，要知道哪天是末日，得在 ItineraryBody 里查
    morning: list[ActivityPlan] = Field(default_factory=list, description="上午活动对象列表")
    # 中午安排；描述会进工具的参数说明，模型看得到
    noon: list[ActivityPlan] = Field(default_factory=list, description="中午活动对象列表")
    # 下午安排
    afternoon: list[ActivityPlan] = Field(default_factory=list, description="下午活动对象列表")
    evening: list[ActivityPlan] = Field(default_factory=list, description="晚上活动对象列表")  # 晚上安排
    # 当天的小贴士
    tips: list[PlanItem] = Field(default_factory=list, description="当天实用小贴士（1~3条：门票/预约/交通接驳/避坑）")


class ItineraryBody(BaseModel):  # 整份行程结构，硬约束都写在这
    """整个行程。检查这几件事：天数不重不漏、每条写得够具体、每个时段有安排、最后一天有返程

    最后一天按返程班次走：返程写在出发时刻所在的时段，返程之前的时段要有安排，之后的时段可以空着。
    人已经坐上车了，不能再给他排"下午逛博物馆"。本地游玩（local）没有返程，末日和平常一样四个时段都要有

    context 里可以带：travel_days 总天数、home 出发城市、return_code 已确认的返程车次号、local 是否本地游玩
    """
    days: list[DayPlan] = Field(min_length=1, description="逐日行程列表，按天序号升序")  # 至少要有一天

    @model_validator(mode="after")  # 字段都校验完再跑这个整体检查
    def _check_days(self, info: ValidationInfo) -> "ItineraryBody":  # info.context 带着总天数和交通日信息
        """字段各自的检查都过了之后，再查跨天的那几条硬约束"""
        nums = [d.day for d in self.days]  # 取出所有天序号
        if len(set(nums)) != len(nums):  # 有重复
            raise ValueError(f"天序号重复：{sorted(nums)}，每天只能出现一次")  # 报错，这段话会原样退给模型

        ctx = info.context or {}  # 取校验时传进来的上下文
        need = ctx.get("travel_days") or 0  # 全程几天
        home, code = str(ctx.get("home") or ""), str(ctx.get("return_code") or "")  # 出发地和返程车次
        local = bool(ctx.get("local"))  # 是不是本地游玩

        frames = ctx.get("frames") or {}  # 交通日信息
        for d in self.days:  # 一天天查
            # 哪些时段必须有内容：平常四个都要；交通日按班次时刻（_slot_plan）；末日没有班次时刻时，只要返程和它之前的
            required = _SLOT_KEYS
            if frames.get(d.day):  # 这天有交通
                plan = _slot_plan(frames[d.day], home)  # 算这天的时段要求
                required = tuple(k for k, s in zip(_SLOT_KEYS, plan["need"]) if s == "req")  # 只有 req 的时段才必写
                for i, key in enumerate(_SLOT_KEYS):  # 四个时段挨个看
                    if plan["need"][i] == "empty" and getattr(d, key):  # 该空着的却写了内容
                        # 报错
                        raise ValueError(f"第 {d.day} 天「{_SLOT_LABELS[key]}」要空着：那时已经在路上或已经返程")
                    for leg in plan["fixed"][i]:  # 这个时段该有的班次
                        # 模型没写这趟车
                        if not any(x.type == "transfer" and x.segment_id == leg.get("segment_id")
                                   for x in getattr(d, key)):
                            # 报错，告诉它写在哪
                            raise ValueError(f"第 {d.day} 天的 {leg['code']}（{leg['dep']} 出发）要写在「{_SLOT_LABELS[key]}」")
            elif need and d.day == need and not local:  # 最后一天又没交通信息，也不是本地游玩
                ret = _return_slot(d.model_dump(), home, code)  # 看返程写在哪个时段
                if ret is None:  # 没写返程
                    # 报错，给个例子
                    raise ValueError(f"第 {need} 天（末日）必须包含返程安排，写在返程班次出发时刻所在的时段，"
                                     f"如“10:05 乘 C2602 回北京”")  # 报错文字接上一行
                required = _SLOT_KEYS[:ret + 1]  # 返程之后的时段就不必写了
            for key in required:  # 必写的时段挨个查
                if not getattr(d, key):  # 是空的
                    # 报错
                    raise ValueError(f"第 {d.day} 天「{_SLOT_LABELS[key]}」没有安排：每个时段至少 1 条")
            if not d.tips:  # 一条小贴士都没有
                # 报错
                raise ValueError(f"第 {d.day} 天缺少 tips：每天至少 1 条实用小贴士（预约/门票/交通接驳/避坑）")
            for key in _SLOT_KEYS + ("tips",):  # 每个时段和小贴士都查字数
                for item in getattr(d, key):  # 每一条
                    text_value = item if isinstance(item, str) else _activity_text(item)
                    if len(text_value.strip()) >= _ITEM_MIN_CHARS:  # 够长就过
                        continue  # 看下一条
                    raise ValueError(  # 太短，报错
                        # 哪天哪个时段哪一条
                        f"第 {d.day} 天「{_SLOT_LABELS.get(key, '小贴士')}」的条目「{text_value.strip()}」"
                        f"只有 {len(text_value.strip())} 字：每条不少于 {_ITEM_MIN_CHARS} 字"  # 只有几个字
                        f"（时间/地点 + 玩法或看点 + 价格或时长）"  # 告诉模型该写什么
                    )  # 报错写完了

        if not need:  # 没传总天数，只能查到这
            return self  # 返回自己

        miss = [d for d in range(1, need + 1) if d not in nums]  # 哪几天没写
        if miss:  # 有漏的
            # 报错
            raise ValueError(f"缺少第 {'、'.join(str(d) for d in miss)} 天：必须恰好覆盖第 1~{need} 天")
        if max(nums) > need:  # 写超了
            raise ValueError(f"超出旅行天数：全程仅 {need} 天，却出现第 {max(nums)} 天")  # 报错
        return self  # 全部通过，mode="after" 要返回自己


# 模型交的行程有缺口时，代码补上的安排（按天轮换着用，免得每天都一样）。
# 开头统一写"自由安排："，让用户一眼看出这是系统留的空档建议，不是规划好的具体行程；
# 不写人均、门票、时长这类数字——代码手里没有真实数据，写了就是编的。
# 清单补坐标时也按"自由安排"跳过（itinerary_plan_service._NOT_A_PLACE_RE），不拿泛泛的话去搜地点
_FILL_MARK = "自由安排："
_ITINERARY_FILL: dict[str, tuple[str, ...]] = {  # 补位文案：模型没写的时段由代码填，只写"自由安排"，不编景点
    "morning": (  # 上午的两种说法，隔天轮换
        _FILL_MARK + "上午在{city}住处附近的街区或公园走走，按体力和天气灵活安排",  # 第一种
        _FILL_MARK + "上午在{city}市区挑一处顺路的小景点慢逛，出发前查好开放时间",  # 第二种
    ),  # 上午写完了
    "noon": (  # 中午的两种说法
        _FILL_MARK + "午餐在{city}就近选一家本地口碑餐馆，避开景点门口的高价店",  # 第一种
        _FILL_MARK + "午餐在{city}吃当地小吃，饭后找地方休息一会儿再出发",  # 第二种
    ),  # 中午写完了
    "afternoon": (  # 下午的两种说法
        _FILL_MARK + "下午在{city}街区闲逛或找家咖啡馆休整，留出体力给晚上",  # 第一种
        _FILL_MARK + "下午在{city}挑一处免费的展馆或公园补充参观，留意闭馆时间",  # 第二种
    ),  # 下午写完了
    "evening": (  # 晚上的两种说法
        _FILL_MARK + "晚上在{city}就近吃晚饭，早点回住处休息，留意末班地铁时间",  # 第一种
        _FILL_MARK + "晚上在{city}的步行街或夜市觅食，饭后回住处，方便第二天出行",  # 第二种
    ),  # 晚上写完了
}  # 补位表写完了


def _fill_item(key: str, day: int, city: str) -> str:  # 取一条补位文字
    """某个时段空着时补一条默认安排：按天换着用，填上当天的城市"""
    # 取这个时段的说法，没有就用通用的
    variants = _ITINERARY_FILL.get(key) or (_FILL_MARK + "{city}按现场情况灵活安排，注意留出交通时间",)
    return variants[(max(1, day) - 1) % len(variants)].replace("{city}", city or "当地")  # 按天轮换，把城市名填进去


_FILL_TIPS: tuple[str, ...] = (  # 小贴士也有两种补位说法
    "提前查询景点开放时间与预约要求，避免现场排队；市内出行优先地铁，避开早晚高峰",  # 第一种
    "当天行程较松，可临时加一处顺路小景点；随身带好身份证与充电宝，注意天气变化",  # 第二种
)  # 常量写完了


def _fill_tip(day: int, city: str) -> str:  # 取一条补位小贴士
    """某天没写小贴士时补一条，按天换着用"""
    return f"{city or '当地'}：{_FILL_TIPS[(max(1, day) - 1) % len(_FILL_TIPS)].strip()}"  # 按天轮换，前面带上城市


def _day_city_map(state) -> list[str]:  # 算每一天在哪座城
    """每天在哪座城市，比如 ["上海", "苏州", "苏州"]。和住宿晚数用的是同一套算法，所以和订的酒店对得上"""
    from app.core.trip_schedule import city_stay_days, ordered_play_cities  # 放函数里 import
    req = state.get("user_requirement") or {}  # 取需求
    days = int(req.get("travel_days") or 0)  # 取天数
    nodes = ordered_play_cities(  # 城市顺序
        str(req.get("departure_city") or ""),  # 出发地
        str(state.get("selected_destination") or "") or str(req.get("destination") or ""),  # 目的地优先用选定的
    )  # 参数写完了
    if not nodes or days <= 0:  # 算不出来
        return []  # 返回空列表
    out: list[str] = []  # 结果放这
    destination = str(state.get("selected_destination") or "") or str(req.get("destination") or "")
    allocations = city_stay_days(
        str(req.get("departure_city") or ""), destination, days, req.get("city_stays")
    )
    for node, night in zip(nodes, allocations):  # 每座城配上用户指定或平均分配的天数
        out.extend([node] * night)  # 住几晚就占几天
    return out  # 交回每天的城市


def _fill_day_cities(days: list, cities: list[str]) -> list:  # 模型写错城市时，按路线改回来
    """模型没写 city，或写的不是这张表里的名字（"北京""天津→北京""天津市"）的那几天，按上面算好的城市写上。
    清单标题、查地图都看这个字段：末日写成出发城市，标题就成了"上海·天津·北京"
    """
    out = []  # 结果放这
    for raw in days or []:  # 每一天
        if not isinstance(raw, dict) or str(raw.get("city") or "").strip() in cities:  # 写的城市在路线上
            out.append(raw)  # 原样留下
            continue  # 看下一天
        try:  # day 字段可能乱写
            day = int(raw.get("day") or 0)  # 取第几天
        except (TypeError, ValueError):  # 转不了
            day = 0  # 按 0 算
        out.append({**raw, "city": cities[day - 1]} if 0 < day <= len(cities) else raw)  # 改成这天该在的城市
    return out  # 交回改好的行程

# ============== 路线检查：行程里只能有已确认路线上的城市 ==============
# 每天在哪座城提示词里列了表（day_cities），模型照样会写别的：用户提过石家庄，车票、酒店都没有，
# 它还是排了第 5 天石家庄、第 6 天北京，清单标题成了"上海·天津·石家庄·北京"。质检也发现不了，所以由代码核对：
# 第一次提交退回模型改，第二次还这么写就删掉，空出来的时段按这天该在的城市补
_GO_TO_WORDS = "前往|去往|赶往|飞往|转往|抵达|到达|乘车去|坐车去|出发去|回到|返回"
# 城市名后面跟的是这些才算真的去那座城。"前往南京东路""前往兰州拉面""回到北京饭店"都不算：
# 这条判定宁可漏也不能误伤，误伤要多等一轮模型，还可能删掉真实内容；漏掉的整天行程有 city 字段那一道查
_GO_TO_END = r"(?=$|[，,。；;、！!？?\s）)]|后|市|方向|[东南西北]?站)"
_OFF_ROUTE_MARK = "路线外城市："  # 退回话里的标记，执行器靠它找路线外的城市


def _day_no(raw) -> int:  # 安全地取第几天，取不到返回 0
    """逐日数据里的第几天，认不出是 0"""
    try:  # 可能转不了整数
        return int(raw.get("day") or 0) if isinstance(raw, dict) else 0  # 转成整数
    except (TypeError, ValueError):  # 转不了
        return 0  # 按 0 算


def _day_allowed(n: int, cities: list[str], frames: dict, home: str, need: int) -> set[str]:  # 这一天允许提到哪些城市
    """第 n 天人可能在哪些城市：这天和前一天住的城市（换城那天两边都算）、当天班次的起止城市，首末日还有出发城市"""
    # 前一天和当天的城市，加上当天班次的起止站
    near = set(cities[max(n - 2, 0):n]) | {c for leg in (frames or {}).get(n, []) for c in (leg["from"], leg["to"])}
    return near | ({home} if home and n in (1, need) else set())  # 第一天和最后一天还允许提到出发地


# 找出写到路线外城市的日子
def _off_route(days: list, cities: list[str], frames: dict, home: str, need: int) -> list[dict]:
    """模型写到路线外的天：[{"day": 5, "city": "石家庄", "items": [去别的城市的条目], "names": [这些城市]}]

    city 不为空：这天整天写的是别的城市。city 为空、items 不为空：这天的城市写对了，个别条目要去别的城市
    （只算写了"前往石家庄""抵达石家庄后"这种的，"北京烤鸭""南京东路"不算）。
    目的地不在城市表里时（婺源、乌镇这种县镇）不查：去那里要经过别的城市，认不准哪些算路线外
    """
    from app.core.intent import named_cities  # 放函数里 import
    from app.data.cities import CITY_PROVINCE  # 全国城市表
    if not cities or any(c not in CITY_PROVINCE for c in cities):  # 路线上有不认识的城市，判断不准就不判
        return []  # 返回空列表
    out: list[dict] = []  # 结果放这
    for d in days or []:  # 每一天
        n = _day_no(d)  # 第几天
        if not 0 < n <= len(cities):  # 超出范围
            continue  # 跳过
        allowed = _day_allowed(n, cities, frames, home, need)  # 这天允许的城市
        wrong = [c for c in named_cities(str(d.get("city") or "")) if c not in allowed]  # 这天标的城市不在允许范围
        hit: dict[str, list[str]] = {}  # 每座城命中的条目
        for activity in (y for key in _SLOT_KEYS for y in _clean_activities(d.get(key))):
            x = _activity_text(activity)
            for c in CITY_PROVINCE:  # 每座城都看一遍
                # 提到了这座城，而且不在允许范围
                if c in x and not any(c in a for a in allowed) \
                        and re.search(rf"(?:{_GO_TO_WORDS})[^，。；]{{0,4}}{re.escape(c)}{_GO_TO_END}", x):
                    hit.setdefault(c, []).append(x)  # 记下这一条
        if wrong or hit:  # 有问题
            # 记下哪天、标错的城市、要删的条目
            out.append({"day": n, "city": wrong[0] if wrong else "", "items": [x for v in hit.values() for x in v],
                        "names": list(dict.fromkeys(wrong + list(hit)))})  # 以及涉及的城市名，去重
    return out  # 交回有问题的日子


def _off_route_names(off: list[dict]) -> str:  # 把涉及的城市名拼起来，保持顺序、去重
    """路线外的城市，写成"石家庄、北京" """
    return "、".join(dict.fromkeys(c for x in off for c in x["names"]))  # dict.fromkeys 去重且不打乱顺序


# 第二次提交还写到路线外：直接删掉
def _drop_off_route(days: list, off: list[dict], cities: list[str]) -> tuple[list, list[str]]:
    """第二次提交还写到路线外（快速通道没有退回这一步，直接到这里）：

    写错城市的那天，模型写的内容全不要，那天写的都是别的城市；个别条目写错的只删那几条。
    空出来的时段由 _normalize_itinerary_days 按这天该在的城市补，班次由 _apply_frames 按已确认的写回去
    """
    by_day = {x["day"]: x for x in off}  # 按天建索引
    out, fixes = [], []  # 修好的行程和改动记录
    for raw in days or []:  # 每一天
        x = by_day.get(_day_no(raw))  # 这天有没有问题
        if x is None:  # 没问题
            out.append(raw)  # 原样留下
            continue  # 看下一天
        d = dict(raw)  # 复制一份再改
        if x["city"]:  # 整天都标错了城市
            d.update({key: [] for key in _SLOT_KEYS + ("tips",)}, city=cities[x["day"] - 1])  # 清空这天，城市改回路线上的
            fixes.append(f"删第 {x['day']} 天（写成了{x['city']}，路线上没有）")  # 记一笔
        else:  # 只有几条写到路线外
            for key in _SLOT_KEYS:  # 每个时段
                d[key] = [y for y in _clean_activities(d.get(key)) if _activity_text(y) not in x["items"]]
            # 记一笔
            fixes.append(f"删第 {x['day']} 天 {len(x['items'])} 条（要去路线外的{'、'.join(x['names'])}）")
        out.append(d)  # 这一天修完了
    return out, fixes  # 交回修好的行程和改动记录


def off_route_note(messages: list, state: dict | None = None) -> str:  # 用户提到的城市被删了，要在回复里说一声
    """这一轮代码删了错城活动时，区分“整条路线没有”与“路线内但日期写错”。

    回复的行程是代码拼的，用户说了"第 5 天去石家庄"，行程里没有，不说一声就是悄悄没办
    但上海本来就在天津→上海路线中、只是模型提前一天写到上海时，不能再说“行程没有上海”。
    """
    names: list[str] = []  # 工具话里提到的路线外城市
    said, this_turn = "", True  # 用户说过的话；从后往前看，默认还在这一轮
    for m in reversed(messages or []):  # 从最新的消息往回看
        kind = getattr(m, "type", None)  # 消息类型
        if kind == "human":  # 用户消息
            this_turn = False  # 再往前就是之前的轮次了
            said += str(getattr(m, "content", "") or "")  # 收集用户说过的话
        elif this_turn and kind == "tool":  # 这一轮的工具回话
            # 从回话里抠标记后面的城市名
            names += [c for part in re.findall(rf"{_OFF_ROUTE_MARK}([^。\n]+)", str(getattr(m, "content", "") or ""))
                      for c in part.split("、")]  # 按顿号切开
    asked = [c for c in dict.fromkeys(names) if c in said]  # 只留用户自己提过的城市
    if not asked:  # 没有用户主动提过的错城
        return ""  # 不额外解释模型自己的错误
    route = set(_day_city_map(state or {}))  # 已确认路线里每天所在的城市
    in_route = [c for c in asked if c in route]  # 城市有确认，只是日期或时段写错
    outside = [c for c in asked if c not in route]  # 城市根本没有车票和酒店
    notes: list[str] = []
    if in_route:
        notes.append(
            f"已删除安排在错误日期或时段的{'、'.join(in_route)}活动；"
            f"{'、'.join(in_route)}仍保留在已确认路线中。"
        )
    if outside:
        notes.append(
            f"这次行程里没有安排{'、'.join(outside)}：还没有确认这里的车票和酒店。"
            f"想去的话直接说「把{outside[0]}加进去」，我再按新路线重新查。"
        )
    return "\n".join(notes)


_ITEM_PAD = "（建议停留 1~2 小时，按现场情况调整）"  # 条目太短时补在后面的话


_BACK_PAD = "，建议在发车前45～60分钟抵达车站安检，按已确认班次乘车返程"  # 返程条目太短时补的话

_TIP_PAD = "，请提前在官方渠道核实预约要求与开放时间"  # 小贴士太短时补的话


def _return_leg(state) -> str:  # 从选好的班次里找回到出发地的那一段
    """已确认的返程那一段的车次文字，比如"C2602 10:05-10:40 二等座54.5元"；没选返程就是空串"""
    city = ((state.get("user_requirement") or {}).get("departure_city")) or ""  # 出发城市
    # 从最后一段往前找，终点是出发城市的就是返程
    return next((str(v) for k, v in reversed(list((state.get("leg_selections") or {}).items()))
                 if v and city and str(k).endswith(f"→{city}")), "")  # 找不到返回空串


def _back_hint(state) -> str:  # 返程那一条的默认写法
    """末日缺返程时补的那句话：选好了返程班次就写班次，没有就写"傍晚返程回到某地" """
    back = _return_leg(state)  # 取返程班次
    if back:  # 有
        return f"按已确认班次返程（{back}）"  # 照班次写
    city = ((state.get("user_requirement") or {}).get("departure_city")) or ""  # 没有就取出发城市
    return f"傍晚返程回到{city}" if city else ""  # 有出发城市就写个大概，没有返回空串


def _itinerary_context(state, need: int) -> dict:  # 拼校验要用的上下文
    """ItineraryBody 检查时要的 context：总天数、出发城市、返程车次号、是不是本地游玩"""
    m = _LEG_HEAD_RE.match(_return_leg(state))  # 从返程班次抠车次
    return {  # 上下文字典
        "travel_days": need,  # 全程几天
        "home": ((state.get("user_requirement") or {}).get("departure_city")) or "",  # 出发城市
        "return_code": m.group(1) if m else "",  # 返程车次，抠不到是空串
        "local": state.get("selected_transport") == "local",  # 是不是本地游玩
        "frames": day_frames(state),    # 交通日几点走几点到
    }  # 字典写完了


def _normalize_itinerary_days(  # 修整行程：缺的补、多的删、太短的补长，保证能通过校验
    days: list[dict], need: int, back_text: str = "", cities: list[str] | None = None,  # 收行程、总天数、返程文字、每天的城市
    *, home: str = "", return_code: str = "", back_slot: int = 3, local: bool = False,  # * 后面的参数必须写名字：出发地、返程车次、返程时段、本地游玩
    frames: dict | None = None,  # 交通日信息
) -> tuple[list[dict], list[str]]:  # 返回修好的行程和改动记录
    """按旅行天数把模型交的行程整理一遍：只补缺的、只删不合法的，模型写好的内容一个字不改

    补的内容按天换着用，并写上当天的城市（cities 由 _day_city_map 算好传进来）；
    漏写 city 的天也顺手补上。

    末日：模型写了返程，返程之后的时段不补（人已经走了）；没写返程，就把 back_text 放进
    back_slot 那个时段（按返程班次的出发时刻算，看不出来就是晚上），同样只补它之前的时段。
    home / return_code / local 和 ItineraryBody 的 context 是一回事
    """
    fixes: list[str] = []  # 记下改了什么
    kept: dict[int, dict] = {}  # 按第几天存下有效的日子
    for raw in days or []:  # 每一天
        if not isinstance(raw, dict):  # 防止模型传了奇怪的东西
            continue  # 跳过
        try:  # day 字段可能乱写
            day = int(raw.get("day") or 0)  # 取第几天
        except (TypeError, ValueError):  # 转不了
            continue  # 跳过
        if day < 1 or (need and day > need) or day in kept:  # 越界或重复
            fixes.append(f"忽略第 {day} 天（越界或重复）")  # 记一笔
            continue  # 跳过
        kept[day] = raw  # 留下这一天
    total = need or (max(kept) if kept else 1)  # 总天数：有要求就按要求，没有就按写到的最大一天
    out: list[dict] = []  # 修好的放这
    for day in range(1, total + 1):  # 从第一天补到最后一天
        d = dict(kept.get(day) or {})  # 复制一份，没有就从空的开始
        d["day"] = day  # 写上第几天
        if not str(d.get("city") or "").strip() and cities and 0 < day <= len(cities):  # 城市没写
            d["city"] = cities[day - 1]  # 按路线补上
            fixes.append(f"补第 {day} 天城市（{cities[day - 1]}）")  # 记一笔
        if day not in kept:  # 这天模型没写
            fixes.append(f"补第 {day} 天")  # 记一笔
        # 交通日按班次时刻定哪些时段要补、在哪座城补（frames 由 trip_schedule.day_frames 算）
        plan = _slot_plan(frames[day], home) if frames and frames.get(day) else None
        if plan:
            unique_legs = list({x.get("segment_id") or x.get("code"): x for x in frames[day]}.values())
            d.update(day_type="transfer", origin_city=unique_legs[0].get("from", ""),
                     destination_city=unique_legs[-1].get("to", ""),
                     transport_segment_ids=[str(x.get("segment_id")) for x in unique_legs if x.get("segment_id")],
                     transport_windows=unique_legs,
                     slot_states={key: plan["need"][i] for i, key in enumerate(_SLOT_KEYS)})
        else:
            d.setdefault("day_type", "stay")
        is_last = bool(need) and day == need and not local and plan is None  # 最后一天要单独处理返程
        for key in _SLOT_KEYS:  # 四个时段挨个看
            default_city = (plan["city"][_SLOT_KEYS.index(key)] if plan else "") or str(d.get("city") or "")
            items = _clean_activities(d.get(key), default_city)
            for item in items:
                text_value = _activity_text(item)
                if len(text_value) < _ITEM_MIN_CHARS:
                    item["content"] = str(item.get("content") or "") + (
                        _BACK_PAD if is_last and _is_return_item(text_value, home, return_code) else _ITEM_PAD)
            d[key] = items
        # 末日先找返程，找不到就按班次时刻放一条；返程之后的时段不补
        fill_upto = len(_SLOT_KEYS) - 1
        if is_last:  # 最后一天
            ret = _return_slot(d, home, return_code)  # 看返程写在哪个时段
            if ret is None:  # 没写返程
                back = back_text or "傍晚按已确认的交通班次返程"  # 用传进来的文字，没有就用默认说法
                if len(back) < _ITEM_MIN_CHARS:  # 太短会被长度检查打回，这里先补长
                    back += _BACK_PAD  # 补长
                ret = back_slot if 0 <= back_slot < len(_SLOT_KEYS) else len(_SLOT_KEYS) - 1  # 放到返程班次所在的时段
                d[_SLOT_KEYS[ret]] = d[_SLOT_KEYS[ret]] + [_activity_dict(
                    back, default_city=home, activity_type="transfer")]
                fixes.append(f"补第 {day} 天返程（{_SLOT_LABELS[_SLOT_KEYS[ret]]}）")  # 记一笔
            fill_upto = ret  # 返程之后的时段不用补位
        for i, key in enumerate(_SLOT_KEYS):  # 四个时段挨个看
            # 只给空着的时段补一条；模型写了内容的时段原样保留。
            # 不为了凑两条去加通用句，同一个时段并排两条会让人以为安排重复了
            if plan and plan["need"][i] == "empty":
                d[key] = []  # 该空着的清空
            elif not d[key] and (plan["need"][i] == "req" if plan else i <= fill_upto):  # 没写，又是必写的时段
                # 填一条"自由安排"
                fill_city = (plan["city"][i] if plan else "") or str(d.get("city") or "")
                d[key] = [_activity_dict(_fill_item(key, day, fill_city), default_city=fill_city,
                                         activity_type="free_time")]
                fixes.append(f"补第 {day} 天{_SLOT_LABELS[key]}")  # 记一笔
            if plan and plan["fixed"][i]:
                existing = {str(x.get("segment_id") or "") for x in _clean_activities(d[key]) if x.get("type") == "transfer"}
                d[key] = _clean_activities(d[key]) + [_leg_item(leg) for leg in plan["fixed"][i]
                                                       if str(leg.get("segment_id") or "") not in existing]
                d[key].sort(key=lambda x: str(x.get("start_time") or "99:99"))
        tips = _clean_items(d.get("tips"))  # 整理小贴士
        tips = [x if len(x) >= _ITEM_MIN_CHARS else x + _TIP_PAD for x in tips]  # 太短的补长
        d["tips"] = tips or [_fill_tip(day, str(d.get("city") or ""))]  # 一条都没有就补一条
        if not tips:  # 确实是补的
            fixes.append(f"补第 {day} 天小贴士")  # 记一笔
        out.append(d)  # 这一天修完了
    return out, fixes  # 交回修好的行程和改动记录


def _fix_kind(fix: str) -> str:  # 把一条改动归到指标的固定类别
    """规范化记录的一条（"补第 4 天中午"）属于哪一类，给指标 routemind_itinerary_fixes_total 用"""
    if fix.startswith(("忽略", "删")):  # 删的
        return "dropped"  # 归为 dropped
    if fix.startswith("放") and "班次" in fix:  # 放班次的
        return "leg"  # 归为 leg
    if "返程" in fix:  # 补返程的
        return "return"  # 归为 return
    if "小贴士" in fix:  # 补小贴士的
        return "tips"  # 归为 tips
    if "城市" in fix:  # 补城市的
        return "city"  # 归为 city
    if any(fix.endswith(label) for label in _SLOT_LABELS.values()):  # 补时段的
        return "slot"  # 归为 slot
    return "day"  # 其余是补整天


def record_fixes(fixes: list[str]) -> None:  # 把改动都记进指标，用数字看模型哪里最常出错
    """把规范化补了哪些地方记进指标（状态机和快速通道都调这个）"""
    from app.core.metrics import ITINERARY_FIXES  # 放函数里 import
    for fix in fixes:  # 每条改动
        ITINERARY_FIXES.labels(_fix_kind(fix)).inc()  # 对应类别加 1


def _errors_text(e: ValidationError) -> str:  # 把校验错误写成一行，这段话会原样回给模型
    """校验错误写成一行：字段上的错带位置（days.3.noon → …），整体检查的错只写原因"""
    parts = []  # 每条错误的文字
    for it in e.errors()[:5]:  # 只取前五条，全给模型它反而抓不住重点
        msg = str(it["msg"]).removeprefix("Value error, ")  # 去掉 pydantic 自动加的前缀
        loc = ".".join(str(x) for x in it["loc"])  # 错误位置，比如 days.3.noon
        parts.append(f"{loc} → {msg}" if loc else msg)  # 有位置就带上，整体错误只写原因
    return "；".join(parts)  # 用分号连起来


@tool  # 把下面的函数包成工具
def submit_itinerary_body_tool(  # 行程步的工具：提交逐日行程结构
        days: list[dict],  # 模型传的逐日行程
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> Command:  # 返回 Command，直接改状态
    """提交结构化逐日行程；校验通过后由系统渲染正文与预算表。
    仅提交数据，禁止自行编写行程正文或预算表格，正文、预算明细表由系统按结构渲染。

    days 中每个时段提交 Activity 对象，包含 start_time、end_time、city、type、title、content。
    普通时段每条不少于15字；交通中和返程后的时段允许空列表。type=transfer 的活动禁止由模型创建，
    系统会根据已确认班次写入唯一交通活动，并补齐 day_type、起止城市和交通段编号。
    """
    state = runtime.state  # 取当前状态
    # 多城天数不够就不收：交上来也排不出完整的行程
    _floor_err = _multi_city_day_floor_error(state)
    if _floor_err:  # 目的地多、天数不够
        app_logger.info(f"[guard] 多目的地天数不足，拒绝提交行程结构：{_floor_err}")  # 记一条，排查时能看到被拒的原因
        return Command(update={  # 拒绝提交，把原因回给模型
            "messages": [ToolMessage(content=_floor_err, tool_call_id=runtime.tool_call_id)]  # 只写 messages，状态不动
        })  # 状态更新写完了
    need = int(((state.get("user_requirement") or {}).get("travel_days")) or 0)  # 取总天数，后面的校验都按它来

    _draft = state.get("itinerary_draft")  # 上一轮第一次提交留下的底稿
    if _draft:  # 这次可能只补交几天：和底稿合并后再校验
        _before = len(days or [])  # 这次交的天数
        days = _merge_day_draft(_draft, days)  # 按 day 号合并
        app_logger.info(f"🧩 行程补交合并：这次交 {_before} 天 + 底稿 {len(_draft)} 天 → {len(days)} 天")

    # 预算表要跟着行程一起渲染，所以预算还没算的话，这里顺手算一遍，和行程一起写进状态。
    # 模型经常把预算工具和本工具放在同一轮调用，两个并行执行，本工具这时读不到预算
    auto_budget: dict = {}
    if not (state.get("budget") or {}).get("total"):  # 状态里还没有预算
        _raw = getattr(summarize_budget_tool, "func", None)  # 拿到预算工具的原始函数
        if _raw is not None:  # 能拿到
            extra = dict(_raw(runtime=runtime).update or {})  # 就地算一次预算，取它要写进状态的内容
            extra.pop("messages", None)  # 消息不用，只要预算数据
            auto_budget = extra  # 留着和行程一起写进状态
            auto_budget.pop("user_requirement", None)  # 需求不用跟着改
            # 记一条
            app_logger.info("预算缺失（与预算工具同轮并行调用）：已由行程提交工具就地补算并同批落库")

    if not (auto_budget.get("budget") or state.get("budget") or {}).get("total"):  # 补算以后还是没有预算
        app_logger.warning("🚫 提交行程结构被拒：预算缺失且就地补算未成功")  # 记一条
        return Command(update={"messages": [ToolMessage(  # 只写 messages，状态一点不动
            content=("❌ 预算尚未计算，无法渲染预算明细表。请先调用 `summarize_budget_tool`"  # 告诉模型先算预算
                     "汇总预算，再调用本工具提交行程结构（顺序：预算 → 行程结构）。"),  # 提示语接上一行
            tool_call_id=runtime.tool_call_id)]})  # 对应这次工具调用

    _cities = _day_city_map(state)  # 每天该在哪座城
    ctx = _itinerary_context(state, need)  # 校验要用的上下文
    # 路线外的城市先按模型原样查，_fill_day_cities 之后 city 就看不出来了。第一次提交退回，第二次还这么写就删
    _off = _off_route(days, _cities, ctx["frames"], ctx["home"], need)
    _off_note = ""  # 路线外的说明，默认没有
    if _off:  # 写到路线外：直接由代码删掉，不整份重写（重写要 2–3 分钟，不值）
        days, _off_fixes = _drop_off_route(days, _off, _cities)  # 代码直接删掉
        _off_note = f"{_OFF_ROUTE_MARK}{_off_route_names(_off)}。"  # 留个标记，执行器靠它告诉用户
        app_logger.warning(f"⚠️ 行程写到路线外，已由代码删除：{'；'.join(_off_fixes[:6])}")  # 记一条
        record_fixes(_off_fixes)  # 记指标
        _off = []  # 已经处理完，清空
    days = _fill_day_cities(days, _cities)  # 城市写错的改回路线上的城市
    days, _frame_fixes = _apply_frames(days, ctx["frames"], ctx["home"])  # 交通日的班次放对时段，不合理的删掉
    if _frame_fixes:  # 真的改过
        # 记一条
        app_logger.warning(f"⚠️ 交通日按已确认班次整理 {len(_frame_fixes)} 处：{'；'.join(_frame_fixes[:6])}")
        record_fixes(_frame_fixes)  # 记指标
    observe_item_chars(days)  # 记一下每条的字数
    _short = _short_items(days)  # 挑出写得太短的条目

    try:  # day 字段可能乱写，先兜着
        body = ItineraryBody.model_validate({"days": days}, context=ctx)  # 校验 一个字典 并转成 ItineraryBody，存到 body
    except ValidationError as e:  # 硬约束没过
        err = _errors_text(e)  # 把错误写成一句话
        fixed, fixes = _normalize_itinerary_days(  # 先试着由代码修整
            days, need, back_text=_back_hint(state), cities=_cities,  # 带上总天数、返程文字和每天的城市
            home=ctx["home"], return_code=ctx["return_code"],  # 出发地和返程车次
            # 返程时段、是否本地、交通日信息
            back_slot=_slot_of_leg(_return_leg(state)), local=ctx["local"], frames=ctx["frames"],
        )  # 报错写完了
        # 缺时段、缺整天、缺小贴士：这一轮第一次交的，先退回模型自己补（补出来的是真安排），
        # 第二次还缺才由代码补"自由安排"。以前一缺就补模板句，行程里一排"自由安排"，看着很空
        gaps = [f for f in fixes if _fix_kind(f) in ("slot", "day", "tips")]
        if (gaps or _short) and not _submitted_before(state):  # 缺东西，又是第一次提交
            app_logger.warning(f"⚠️ 行程结构未过校验（本轮第 1 次提交）：{err}")  # 记一条
            return _ask_rewrite(runtime, need, gaps, _short, _off, _cities, draft=days)  # 只让模型补有问题的那几天
        app_logger.warning(f"⚠️ 行程结构未过校验，转由代码规范化（{need} 天）：{err}")  # 第二次还不行，改由代码兜底
        try:  # day 字段可能乱写，先兜着
            body = ItineraryBody.model_validate({"days": fixed}, context=ctx)  # 用修好的版本再校验一次
        except ValidationError as e2:  # 还是不过
            err2 = _errors_text(e2)  # 把错误写成一句话
            app_logger.warning(f"❌ 规范化后仍未通过（不应发生）：{err2}")  # 按理不会走到这，走到了记一条
            return Command(update={"messages": [ToolMessage(  # 只写 messages，状态一点不动
                content=(f"行程结构校验失败（全程 {need} 天）：{err2}\n"  # 告诉模型哪里不对
                         f"请修正后重新调用本工具提交完整结构（只提交数据，不要输出正文）"),  # 要求重新提交
                tool_call_id=runtime.tool_call_id)]})  # 对应这次工具调用
        app_logger.warning(f"⚠️ 已由代码规范化 {len(fixes)} 处：{'；'.join(fixes[:6])}")  # 记一条
        record_fixes(fixes)  # 记指标
        fixes_note = f"（系统已按 {need} 天规范化 {len(fixes)} 处空缺）" if fixes else ""  # 告诉模型代码补了几处
    else:  # 只有几条写到路线外
        if (_short or _off) and not _submitted_before(state):  # 硬约束过了，但太短或写到路线外，第一次也退回
            return _ask_rewrite(runtime, need, [], _short, _off, _cities, draft=days)  # 只补写太短的那几天
        fixes_note = ""  # 没有修整，说明留空

    dumped = [d.model_dump() for d in body.days]  # 转成普通字典，才能存进状态
    # 记一条
    app_logger.info(f"✅ 行程结构就绪：{len(dumped)} 天（末日含返程）{fixes_note}，正文交由代码渲染")
    return Command(update={  # 到这才真正写状态
        "messages": [ToolMessage(  # 先给模型回话
            # 告诉模型收到了
            content=(f"✅ 已接收 {len(dumped)} 天行程结构{fixes_note}。{_off_note}正文与预算表由系统渲染，"
                     f"本轮不要再输出任何行程正文、时段列表或预算表格，只回一句邀请语："  # 不要再写正文，正文由代码拼
                     f"「如需调整（天数/预算/目的地等），直接告诉我即可。」"),  # 只回一句邀请语
            tool_call_id=runtime.tool_call_id)],  # 对应这次工具调用
        **auto_budget,  # 如果就地补算过预算，一起写进状态
        "itinerary_body": dumped,  # 逐日行程结构，代码靠它拼正文
        "itinerary_draft": None,  # 收下了，底稿清掉
        "itinerary": [{"day_number": d["day"]} for d in dumped],  # 只留每天的序号，给简单结构用
        "current_step": "budget_summarization",  # 进入预算步
    })  # 状态更新写完了


# ============== 预算汇总工具 ==============
@tool  # 把下面的函数包成工具
def summarize_budget_tool(  # 预算工具：钱的计算全由代码做，模型只给它能查到的票价
        attraction_tickets: list[dict] = None,  # 查到的真实门票价格，可以不传
        transport_price_per_person: float = None,  # 人均交通费，可以不传
        hotel_price_per_night: float = None,  # 每晚房价，可以不传
        hotel_rooms: int = None,  # 几间房，可以不传
        travel_days: int = None,  # 模型传的天数，只用来比对，不会改需求
        budget_max: float = None,  # 预算上限，可以不传
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> Command:  # 返回 Command，直接改状态
    """
    汇总各项费用，生成预算明细。
    Args:
        attraction_tickets: 真实门票列表，格式 [{"name": "景点名", "price": 单人票价(元)}]；
                            提取不到真实票价时可省略，门票项回退人均估算法。
        transport_price_per_person: 真实人均交通价（元，取自已选定班次）；
                                    省略时回退 500 元/人估算。
        hotel_price_per_night: 真实每晚房价（元，取自已选定酒店）；
                               省略时回退 300 元/晚估算。
        hotel_rooms: 房间数；省略时按每间2人自动折算（ceil(总人数/2)）。
        travel_days: 不用传。天数以需求为准；用户要改天数时由系统按用户原话处理（回到交通步重新查询），这里传了也不生效。
        budget_max: 覆盖人均预算上限；用户调整预算时必传，省略则使用状态机记录的budget_max。
    预算明细包含：交通费用、住宿费用、餐饮费用、景点门票、其他杂费
    """
    app_logger.info("开始计算预算...")  # 记一条
    state = runtime.state  # 取当前状态

    def _legs_price_per_person() -> float | None:  # 小函数：算人均交通费，优先用卡片上选的真实票价
        """所有段的人均票价加起来；没价格的段按有价格的段的平均价补上，一段价格都没有就返回 None"""
        # 取已确认的票价，只要大于 0 的
        booked = [float(v) for v in (state.get("leg_prices") or {}).values() if float(v) > 0]
        if not booked:  # 一个都没有
            return None  # 天数够
        # 卡片上没票、只占了个位的段，还有没拿到报价的航班，都不会写进 leg_prices。
        # 这些段不能按 0 元算，不然多段行程的交通费会少一截。快速通道 _build_budget 也是这么补的
        missing = max(len(_expected_legs(state)) - len(booked), 0)
        return sum(booked) + sum(booked) / len(booked) * missing  # 已知票价加起来，再按平均价补上没查到的段

    def _hotel_price_per_night_from_book() -> float | None:  # 小函数：算每晚房价，优先用卡片上选的真实价格
        """选好的酒店平均每晚多少钱；一家都没有就返回 None"""
        # 取已确认的房价，只要大于 0 的
        booked = [float(v) for v in (state.get("stay_prices") or {}).values() if float(v) > 0]
        return (sum(booked) / len(booked)) if booked else None  # 取平均；一个都没有就返回 None

    requirement = state["user_requirement"]  # 取需求
    total_people = requirement["adult_count"] + requirement["children_count"]  # 总人数

    # 天数只认需求里的。以前这里传什么就按什么算，还写回需求：行程按新天数排，已订的车次、酒店日期却是旧的。
    # 改天数现在由 days_change_service 按用户原话处理，会作废旧的交通和住宿
    _asked_days = travel_days
    travel_days = int(requirement["travel_days"])  # 天数以需求为准，预算工具不能改天数
    if isinstance(_asked_days, int) and _asked_days > 0 and _asked_days != travel_days:  # 模型传的和需求不一样
        # 记一条，仍按需求算
        app_logger.warning(f"⚠️ 预算工具收到 travel_days={_asked_days}，和需求的 {travel_days} 天不一致，按需求算")

    import math  # 向上取整要用
    nights = max(travel_days - 1, 1)  # 住几晚：天数减 1，至少 1 晚
    # 房间数：模型给了就用
    rooms = hotel_rooms if isinstance(hotel_rooms, int) and hotel_rooms > 0 \
        else max(math.ceil(total_people / 2), 1)

    # 价格先看 leg_prices / stay_prices，没有再用模型传的，都没有才估。
    # 前两个是用户在卡片上选、或者代码代选时写进去的，都对得上真实候选；模型传的价没法核对。
    # 多段行程里模型常常只报一段的票价，要是它优先，就会把几段的合计盖掉，交通费算少了
    def _arg_price(value) -> float | None:
        return float(value) if isinstance(value, (int, float)) and value > 0 else None  # 只认正数，别的当没给

    _transport_pp = _legs_price_per_person() or _arg_price(transport_price_per_person)  # 交通费：真实票价优先，其次才是模型传的
    _hotel_pn = _hotel_price_per_night_from_book() or _arg_price(hotel_price_per_night)  # 房价：真实价格优先，其次才是模型传的

    # 一个真实票价都没有时，按每段 500 元/人估，段数越多估得越多（快速通道也是这么估的）。
    # 段数用 _expected_legs 算，返程那段也算在内
    total_legs = len(_expected_legs(state))
    transport_cost = (_transport_pp if _transport_pp and _transport_pp > 0  # 有价格就用，没有按每段 500 元估
                      else 500 * max(total_legs, 1)) * total_people  # 再乘人数
    from app.core.trip_schedule import stay_cost_per_room  # 放函数里 import
    _stay = stay_cost_per_room(requirement.get("departure_city") or "",  # 按每站实际付几晚算一间房的总房费
                               # 目的地优先用选定的
                               state.get("selected_destination") or requirement.get("destination") or "",
                               travel_days, state.get("stay_prices"),
                               requirement.get("city_stays"))  # 天数、各城房价和可选的用户分配
    accommodation_cost = (_stay * rooms if _stay  # 有实际房费就用，再乘房间数
                          # 否则按均价估，没有均价按每晚 300 元
                          else (_hotel_pn if _hotel_pn and _hotel_pn > 0 else 300) * nights * rooms)
    food_cost = 150 * travel_days * total_people  # 餐饮按每人每天 150 元估

    real_tickets = [  # 只留合法的门票记录
        t for t in (attraction_tickets or [])  # 模型传的列表，没有就是空的
        # 要有名字和数字价格
        if isinstance(t, dict) and t.get("name") and isinstance(t.get("price"), (int, float)) and t["price"] >= 0
    ]  # 筛选写完了
    if real_tickets:  # 有真实票价
        attractions_cost = sum(float(t["price"]) for t in real_tickets) * total_people  # 加起来再乘人数
        ticket_desc = "、".join(f"{t['name']} {t['price']:.0f}元" for t in real_tickets)  # 拼成说明文字
    else:  # 只有几条写到路线外
        attractions_cost = 200 * travel_days * total_people  # 没有真实票价，按每人每天 200 元估
        ticket_desc = f"按 {200}元/人/天 估算"  # 写明是估的

    misc_cost = 100 * travel_days * total_people  # 杂费按每人每天 100 元估
    # 五项加起来就是总价
    total_cost = transport_cost + accommodation_cost + food_cost + attractions_cost + misc_cost
    per_person = total_cost / total_people if total_people else total_cost  # 人均；防止人数是 0

    budget_max_eff = (budget_max if isinstance(budget_max, (int, float)) and budget_max > 0  # 预算上限：模型传了就用
                      else requirement.get("budget_max"))  # 否则用需求里的
    if isinstance(budget_max_eff, (int, float)) and budget_max_eff > 0:  # 有上限才比较
        # 给出结论
        verdict = "人均未超预算" if per_person <= budget_max_eff else "人均超预算（建议下调住宿档位或减天数）"
    else:  # 只有几条写到路线外
        verdict = "未提供预算上限，仅作参考"  # 没填上限，只作参考

    budget_breakdown = {  # 预算明细，写进状态，后面拼正文要用
        "transport": transport_cost,  # 交通费
        "accommodation": accommodation_cost,  # 住宿费
        "food": food_cost,  # 餐饮费
        "attractions": attractions_cost,  # 门票费
        # 记下门票钱是真实票价还是估的，渲染预算表时按它写说明，免得金额是真的、说明却写"估算"
        "attractions_source": "real" if real_tickets else "estimated",
        "misc": misc_cost,  # 杂费
        "total": total_cost  # 总价
    }  # 补位表写完了

    requirement = dict(requirement)  # 复制一份需求再改
    if isinstance(budget_max_eff, (int, float)) and budget_max_eff > 0:  # 有上限
        requirement["budget_max"] = budget_max_eff  # 写回需求

    return Command(update={  # 把结果写进状态
        "messages": [  # 先给模型回话
            ToolMessage(  # 工具的回话消息
                # 总览：几人、几晚、几间房
                content=f"预算汇总完成（{total_people} 人 / {nights} 晚 / {rooms} 间房）！\n"
                        # 交通费和人均
                        f"   - 交通：{transport_cost:.2f} 元（人均 {transport_cost/total_people:.0f}）\n"
                        # 住宿费
                        f"   - 住宿：{accommodation_cost:.2f} 元（{rooms} 间 × {nights} 晚）\n"
                        f"   - 餐饮：{food_cost:.2f} 元（{150}元/人/天）\n"  # 餐饮费
                        f"   - 门票：{attractions_cost:.2f} 元（{ticket_desc}）\n"  # 门票费和来源
                        f"   - 其他：{misc_cost:.2f} 元\n"  # 杂费
                        f"总计：{total_cost:.2f} 元（{total_people} 人总价）\n"  # 总价
                        f"人均：{per_person:.2f} 元\n"  # 人均
                        f"预算结论：{verdict}"  # 有没有超预算
                        # 模型想改天数时提醒它，改天数不归这个工具管
                        + (f"\n（天数按需求的 {travel_days} 天算；改天数由系统按用户原话处理，不能在这里改）"
                           # 只有传的天数和需求不一样才提醒
                           if isinstance(_asked_days, int) and _asked_days > 0 and _asked_days != travel_days else ""),
                tool_call_id=runtime.tool_call_id  # 对应这次工具调用
            )  # 报错写完了
        ],  # 消息列表写完了
        "budget": budget_breakdown,  # 预算明细写进状态
        "user_requirement": requirement,  # 需求也可能更新了上限
    })  # 状态更新写完了
