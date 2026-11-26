"""多段高铁卡片的数据：同时查每一段的车次，拼成卡片要的数据；用户提交后核对选的对不对

  1. 数据是真的：直接用项目里已有的 12306 工具（get-tickets）查真实车次，不写假数据；
  2. 几段同时查（asyncio.gather），总共只等最慢的那一段；
  3. 这里只负责拼数据：拿原文 → parse_ticket_rows 解析 → 拼成 TrainMultiSegmentPayload；
  4. 不检查时间：不比较到站和发车的先后，不逐段确认，也不锁票；
  5. 提交时只核对 segment_id、option_id 在不在候选里（option_id = 车次-发车时刻-到达站，
     因为同一段里车次号可能重复），也不检查时间
"""
import asyncio  # asyncio：各段一起查
import json
import re
from datetime import datetime  # 记录每一段的查询时间，卡片上标"查询于 …"
from typing import Any, Awaitable, Callable, Optional  # 类型提示

from langchain_core.tools import BaseTool  # 工具基类

from app.capabilities.base import PayloadCache  # 提交核对用的缓存
from app.capabilities.train_multi_segment.train_skill_schema import (  # 高铁卡片的几个结构
    TRAIN_MULTI_SEGMENT_SKILL,  # 卡片名字
    TrainLeg,  # 一段的查询参数
    TrainMultiSegmentPayload,  # 整张卡片
    TrainOption,  # 一个候选车次
    TrainSegment,  # 一段的候选
    StationOption,
    TrainSearchCriteria,
    TrainRequeryResult,
    TrainSubmitPayload,  # 提交的内容
    TrainSubmitResult,  # 提交的结果
)  # 导入写完了
from app.tools.mcp_tools import get_all_mcp_tools  # 取全部 MCP 工具
from app.tools.mcp_parsers import parse_ticket_rows, raw_ticket_row_count  # 解析 12306 文本并统计原始车次
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 席别的优先顺序和 mcp_parsers._SEAT_ORDER 一样，保证取到的是同一档票价
_SEAT_PRIORITY = ("二等座", "硬座", "一等座", "硬卧", "软卧", "无座")

# 查询工具找一次就存起来，几段同时查时共用同一个工具
_QUERY_TOOL: Optional[BaseTool] = None
_STATION_TOOL: Optional[BaseTool] = None
_STATION_CACHE: dict[str, list[StationOption]] = {}
_STATION_NAME_KEYS = ("station_name", "stationName", "station", "name")
_STATION_CODE_KEYS = ("station_code", "stationCode", "station_telecode", "telecode", "code")
_MCP_CONTAINER_KEYS = ("content", "structuredContent", "structured_content", "data", "stations", "result")
_MCP_METADATA_KEYS = {
    "type", "text", "id", "content", "role", "mimeType", "mime_type",
    "structuredContent", "structured_content",
}

# 最近一次发给前端的候选：提交时就拿它来核对（前端显示的就是这一份）
# 按 cache_key 分开存（交通步传会话 id），几个会话同时用也不会互相覆盖。
# 以前是一个全局变量，几个人同时用时会互相覆盖，提交时核对到的是别人的候选
_PAYLOAD_CACHE: PayloadCache[TrainMultiSegmentPayload] = PayloadCache("train")


# 取缓存的卡片，提交核对用
def get_cached_payload(cache_key: Optional[str] = None) -> Optional[TrainMultiSegmentPayload]:
    """取这个会话最近一次发给前端的候选（提交时核对用），没有就返回 None"""
    return _PAYLOAD_CACHE.get(cache_key)  # 按会话取


def train_score(minutes: int, price: float) -> float:  # 打分：越小越好，耗时为主，价格为辅
    """给一趟车打分：历时（分钟）+ 票价/10（1 分钟大约算 0.1 元），越低越好

    状态机的自动代选（train_flow._pick_best）和快速通道（express._pick_train）都用这个函数，
    同一批候选两边挑出来的是同一趟车
    """
    return minutes + float(price) / 10  # 分钟数加票价的十分之一


async def _resolve_query_tool() -> Optional[BaseTool]:  # 找 12306 的查票工具
    """找到 12306 查车票的工具：看它的必填参数有没有 date、fromStation、toStation，不写死工具名

    要用 get_all_mcp_tools() 拿到的原始工具，因为这里要解析 12306 返回的完整原文
    """
    global _QUERY_TOOL  # 要改模块级变量，声明一下
    if _QUERY_TOOL is not None:  # 之前找到过
        return _QUERY_TOOL  # 直接用
    # get-interline-tickets（中转票）的必填参数也正好是这三个（见 tests/fixtures/mcp_samples/_tools.json），
    # 只按参数认的话，哪个排在前面就用哪个；中转票的返回格式不一样，解析出来是 0 趟。所以先按名字找 get-tickets
    for item in sorted(await get_all_mcp_tools(), key=lambda t: getattr(t, "name", "") != "get-tickets"):
        schema = item.args_schema if isinstance(item.args_schema, dict) else {}  # 取工具的参数说明
        # 按"必须有 date、fromStation、toStation 三个参数"来认 12306 的工具，不写死工具名
        if {"date", "fromStation", "toStation"} <= set(schema.get("required") or []):
            _QUERY_TOOL = item  # 找到了，存起来
            app_logger.info(f"🚄 train_multi_segment 复用 12306 工具：{item.name}")  # 记一条
            return _QUERY_TOOL  # 交回工具
    # 没找到
    app_logger.warning("⚠️ train_multi_segment 未找到 12306 车票查询工具（date/fromStation/toStation）")
    return None  # 返回 None


async def _resolve_station_tool() -> Optional[BaseTool]:
    global _STATION_TOOL
    if _STATION_TOOL is not None:
        return _STATION_TOOL
    for item in await get_all_mcp_tools():
        if getattr(item, "name", "") == "get-stations-code-in-city":
            _STATION_TOOL = item
            return item
    return None


def _parse_station_options(raw: Any) -> list[StationOption]:
    """把 MCP 各种包络统一解析成真实车站，绝不把 type/text/id 当成站名。

    langchain MCP 工具常返回 content=[{type: "text", text: "...", id: "..."}]；
    text 里才是车站 JSON。旧实现看到这个全字符串 dict 后把字典键当成车站名，
    前端下拉框因此出现 type、text、id。这里先解包内容块，再识别车站记录。
    """
    out: list[StationOption] = []
    seen_codes: set[str] = set()
    metadata_names = {item.lower() for item in _MCP_METADATA_KEYS}

    def add(name: Any, code: Any) -> None:
        station_name = str(name or "").strip()
        station_code = str(code or "").strip().upper()
        if not station_name or not station_code:
            return
        if station_name.lower() in metadata_names:
            return
        # 12306 telecode 通常是 3 位大写字母；保留数字兼容扩展编码，但拒绝整段 JSON/自然语言。
        if not re.fullmatch(r"[A-Z0-9]{2,10}", station_code):
            return
        if station_code in seen_codes:
            return
        seen_codes.add(station_code)
        out.append(StationOption(name=station_name, code=station_code))

    def visit(value: Any) -> None:
        if value is None:
            return

        # Pydantic/MCP 内容对象优先转成普通结构；部分 ToolResult 只有 content 属性。
        if hasattr(value, "model_dump") and callable(value.model_dump):
            visit(value.model_dump())
            return
        if not isinstance(value, (str, bytes, dict, list, tuple)) and hasattr(value, "content"):
            visit(value.content)
            return
        if not isinstance(value, (str, bytes, dict, list, tuple)) and hasattr(value, "text"):
            visit(value.text)
            return

        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="ignore")
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return
            try:
                visit(json.loads(text))
                return
            except json.JSONDecodeError:
                pairs = re.findall(
                    r"(?:station_name|stationName|station|name|车站名称|车站)"
                    r"[\"'：:\s]+([^,，}\]\n]+).*?"
                    r"(?:station_code|stationCode|station_telecode|telecode|code)"
                    r"[\"'：:\s]+([A-Z0-9]+)",
                    text,
                    re.I,
                )
                for name, code in pairs:
                    add(name.strip(' \"\''), code)
                return

        if isinstance(value, (list, tuple)):
            for item in value:
                visit(item)
            return

        if not isinstance(value, dict):
            return

        name = next((value.get(key) for key in _STATION_NAME_KEYS if value.get(key)), None)
        code = next((value.get(key) for key in _STATION_CODE_KEYS if value.get(key)), None)
        if name is not None and code is not None:
            add(name, code)
            return

        # MCP TextContent：真正的结果位于 text 中，type/id 只是协议元数据。
        if isinstance(value.get("text"), str):
            visit(value["text"])
            return

        found_container = False
        for key in _MCP_CONTAINER_KEYS:
            if key in value:
                found_container = True
                visit(value[key])
        if found_container:
            return

        # 兼容 {"北京南": "VNP", "北京西": "BXP"} 这种简写，同时过滤协议元数据。
        for item_name, item_code in value.items():
            if item_name in _MCP_METADATA_KEYS:
                continue
            if isinstance(item_code, str):
                add(item_name, item_code)
            else:
                # 某些服务以城市名作为外层键：{"北京": [{station_name: ..., station_code: ...}]}。
                visit(item_code)

    visit(raw)
    return out


async def _stations_for_city(city: str) -> list[StationOption]:
    if city in _STATION_CACHE:
        return _STATION_CACHE[city]
    tool = await _resolve_station_tool()
    if tool is None:
        return []
    try:
        stations = _parse_station_options(await tool.ainvoke({"city": city}))
    except Exception as exc:
        app_logger.warning(f"⚠️ 查询{city}真实车站失败：{exc}")
        return []
    _STATION_CACHE[city] = stations
    return stations


def _pick_seat(seats: dict, prefer: str) -> Optional[tuple[str, tuple[str, float]]]:  # 按偏好挑座位
    """挑席别：先用用户想要的，没有就按 _SEAT_PRIORITY 的顺序找，再没有就用返回的第一个"""
    if prefer and prefer in seats:  # 偏好的座位有
        return prefer, seats[prefer]  # 就用它
    for name in _SEAT_PRIORITY:  # 否则按优先顺序看
        if name in seats:  # 有这种座位
            return name, seats[name]  # 用它
    if seats:  # 都没有但有别的
        name = next(iter(seats))  # 取第一个
        return name, seats[name]  # 用它
    return None  # 没有座位信息


def _ticket_status(raw_status: str) -> str:  # 把各种票况说法统一一下
    """统一余票状态的写法：有 → 有票，无 → 无票，候补照旧，纯数字 → N张（前端原样显示）"""
    text = (raw_status or "").strip()  # 去掉首尾空白
    if text in ("有", "有票"):  # 有票的说法
        return "有票"  # 统一成有票
    if text in ("无", "无票", "--", "*", ""):  # 没票的说法
        return "无票" if text else "未知"  # 空的算未知，其余算无票
    if "候补" in text:  # 候补
        return "候补"  # 统一成候补
    # 判断"整串都是数字"用 str.isdecimal() 就够了
    if text.isdecimal():
        return f"{text}张"  # 纯数字就是几张
    return text  # 其余原样


def ticket_available(raw_status: str) -> bool:  # 判断买不买得到
    """这个余票状态能不能买：有票、候补、N张、剩余N张算能买；无票、空的（不知道）和其他看不懂的都不算

    状态机自动代选和快速通道都用这一个判断。以前两边各写一套：快速通道不认纯数字的余票，
    状态机又把"不知道"和没见过的状态当成能买，同一份数据两边会挑出不同的车
    """
    s = _ticket_status(raw_status)  # 先统一说法
    return s in ("有票", "候补") or s.endswith("张") or s.startswith("剩余")  # 有票、候补、有具体张数都算

def option_id_of(row: dict) -> str:  # 生成候选的编号，提交时靠它核对
    """一段里每一趟车的唯一标识：车次-发车时刻-到达站

    12306 的真实数据里车次号不唯一：同一段可能有同一个车次、到不同站的两趟
    （比如 G1308 08:36，一趟到"石家庄"、一趟到"正定机场"）。要是拿车次号当标识，
    前端会把两趟一起勾上，后端记的时候也只会取到第一趟（到达站、票价全错）。
    所以凡是要分清"哪一趟"的地方（选中、核对、记录）都用这个标识
    """
    return f"{row.get('code')}-{row.get('dep')}-{row.get('to')}"  # 车次、发车时间、到达站拼起来，同一天唯一


def train_option_score(o: "TrainOption") -> float:  # 给卡片候选打分
    """卡片上排候选用的分：历时 + 票价/10，买不到票的往后排"""
    from app.capabilities.base import duration_to_minutes  # 放函数里 import
    # 买得到的加 0 分，买不到的排后面
    return train_score(duration_to_minutes(o.duration), float(o.price)) + (0 if ticket_available(o.ticketStatus) else 500)


def _rows_to_options(rows: list[dict], prefer_seat: str, limit: int) -> list[TrainOption]:  # 把解析出来的车次转成卡片候选
    """12306 原始数据 → TrainOption，取 limit 趟给卡片

    以前按发车时间取最前面 limit 趟，卡片上全是凌晨和早上的车。现在合理时间（06:00~22:00）、
    综合分低的优先，挑好再按发车时间排（见 capabilities/base/selection.py）
    """
    from app.capabilities.base.selection import shortlist  # 放函数里 import
    options: list[TrainOption] = []  # 结果放这
    for row in rows:  # 每趟车
        picked = _pick_seat(row.get("seats") or {}, prefer_seat)  # 挑座位
        if not picked:                       # 没有任何席别的数据（多半是卖完了或者没返回票价），这趟跳过
            continue  # 没座位信息就跳过
        seat_name, (status, price) = picked  # 拆出座位名、票况、票价
        options.append(TrainOption(  # 建一个候选
            trainNo=row["code"], startTime=row["dep"], endTime=row["arr"],  # 车次和时间
            startStation=row["from"], endStation=row["to"], duration=row["dur"],  # 起止站和历时
            price=float(price), seatType=seat_name, ticketStatus=_ticket_status(status),  # 票价、座位、票况
            option_id=option_id_of(row),  # 提交核对用的编号
        ))  # 候选写完了
    return shortlist(options, lambda o: o.startTime, train_option_score, limit)  # 挑出要显示的几趟


async def _query_one_leg(  # 查一段，失败只影响这一段
    query_tool: BaseTool, segment_id: str, leg: TrainLeg, prefer_seat: str, limit: int,
    from_stations: list[StationOption] | None = None, to_stations: list[StationOption] | None = None,
) -> TrainSegment:  # 返回这一段的卡片数据
    """查一段的车次（由 asyncio.gather 几段一起调）；出任何错都返回空的 train_list，不抛"""
    travel_date = (leg.travel_date or "").strip()  # 这段的日期
    try:  # 可能失败
        raw = await query_tool.ainvoke({  # 调 12306
            "date": travel_date, "fromStation": leg.from_, "toStation": leg.to,  # 日期和起止站
        })  # 调用写完了
    except Exception as exc:                 # 一段失败不影响其他段，前端把空的那段显示成灰色
        # 记一条
        app_logger.warning(f"⚠️ train_multi_segment {segment_id}（{leg.from_}→{leg.to}）查询异常：{exc}")
        return TrainSegment(  # 返回空段，别的段不受影响
            segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
            date=travel_date, train_list=[],  # 日期，候选是空的
            from_station_options=from_stations or [], to_station_options=to_stations or [],
            query_status="QUERY_FAILED", query_message="12306 数据源查询失败，请稍后重试",
            queried_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # 失败也记时间，前端能标"这条是刚查的"
        )  # 返回写完了
    rows = parse_ticket_rows(raw)  # 解析文本
    full = _rows_to_options(rows, prefer_seat, 200)
    options = _rows_to_options(rows, prefer_seat, limit)  # 转成候选
    status = "OK" if options else ("NO_AVAILABLE_TICKET" if rows else "NO_MATCH")
    app_logger.info(  # 记一条
        f"🚄 train_multi_segment {segment_id} {leg.from_}→{leg.to} {travel_date} "  # 查了多少趟
        f"解析 {len(rows)} 趟 → 取 {len(options)} 趟"  # 日志接上一行
    )  # 日志写完了
    return TrainSegment(  # 返回这一段的数据
        segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
        date=travel_date, train_list=options,  # 日期和候选
        full_train_list=full, from_station_options=from_stations or [], to_station_options=to_stations or [],
        query_status=status, queried_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # 标查询时间（含"没班次"的结果）
        query_message="" if status == "OK" else ("查询成功，但暂时没有可购买席位" if rows else "当前条件内没有匹配班次"),
    )  # 返回写完了


async def build_train_segment(  # 只查一段（段级重查 / 重启后修复单段用）
    leg: TrainLeg, segment_id: str, seat_type: str = "二等座", max_options: int = 10,
) -> TrainSegment:
    """只查这一段，返回卡片数据；失败返回空段，不抛异常

    和 build_train_multi_segment_payload 的区别：只打一次 12306，
    用于"用户只改一段的站/席别"和"旧卡片只有部分段的车站数据脏了"。
    """
    query_tool = await _resolve_query_tool()  # 找查票工具
    if query_tool is None:  # 数据源不可用
        return TrainSegment(  # 返回空段
            segment_id=segment_id, from_=leg.from_, to=leg.to, date=(leg.travel_date or "").strip(),
            train_list=[], query_status="QUERY_FAILED", query_message="12306 数据源暂不可用",
            queried_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )  # 空段写完了
    from_stations, to_stations = await asyncio.gather(  # 两座城的车站一起查
        _stations_for_city(leg.from_), _stations_for_city(leg.to),
    )
    return await _query_one_leg(  # 查这一段
        query_tool, segment_id, leg, seat_type, max_options, from_stations, to_stations,
    )


async def build_train_multi_segment_payload(  # 查全部交通段，拼成一张卡片
    legs: list[Any],  # 各段的参数
    seat_type: str = "二等座",  # 默认看二等座
    max_options_per_leg: int = 10,  # 每段最多几趟
    cache_key: Optional[str] = None,  # 缓存键，用会话 id
) -> TrainMultiSegmentPayload:  # 返回卡片数据
    """同时查全部段，拼成卡片要的数据，并存一份给提交时核对（不是工具，代码直接调）

    legs 有几段就查几段；日期是空的就原样空着让前端显示，不推算、不检查先后。
    cache_key 一般传会话 id，保证提交时核对的是这个会话自己的候选
    """
    try:  # 入参可能不合法
        # 统一成 TrainLeg
        parsed = [leg if isinstance(leg, TrainLeg) else TrainLeg.model_validate(leg) for leg in legs]
    except Exception as exc:  # 不合法
        app_logger.warning(f"⚠️ train_multi_segment 入参不合法，已降级为空 payload：{exc}")  # 记一条
        return TrainMultiSegmentPayload(segments=[])  # 返回空卡片，不抛异常
    if not parsed:  # 没有交通段
        return TrainMultiSegmentPayload(segments=[])  # 返回空卡片
    query_tool = await _resolve_query_tool()  # 找查票工具
    if query_tool is None:                   # 数据源用不了：返回空的段，不抛错打断对话
        empty = TrainMultiSegmentPayload(segments=[  # 工具没有：每段都给空的
            TrainSegment(segment_id=f"s{i}", from_=leg.from_, to=leg.to,  # 段号和起止站
                         date=(leg.travel_date or "").strip(), train_list=[], query_status="QUERY_FAILED",
                         query_message="12306 数据源暂不可用")
            for i, leg in enumerate(parsed, 1)  # 每一段
        ])  # 卡片写完了
        _PAYLOAD_CACHE.store(empty, cache_key)  # 提交核对也要这份
        return empty  # 返回空卡片
    cities = list(dict.fromkeys([x for leg in parsed for x in (leg.from_, leg.to)]))
    station_results = await asyncio.gather(*[_stations_for_city(city) for city in cities])
    stations = dict(zip(cities, station_results))
    # 全部段同时查：总共只等最慢的那一段
    segments = await asyncio.gather(*[
        _query_one_leg(query_tool, f"s{index}", leg, seat_type, max_options_per_leg,
                       stations.get(leg.from_), stations.get(leg.to))
        for index, leg in enumerate(parsed, 1)  # 段号从 s1 开始
    ])  # 等全部查完
    payload = TrainMultiSegmentPayload(segments=list(segments))  # 拼成整张卡片
    _PAYLOAD_CACHE.store(payload, cache_key)  # 存一份，提交时核对"选的这趟存不存在"
    return payload  # 交回卡片


def _valid_clock(value: str | None) -> bool:
    return value is None or bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value))


def _station_name(options: list[StationOption], code: str | None) -> str | None:
    """把用户提交的 station_code 换回 MCP 车次结果中的真实站名。"""
    if not code:
        return None
    return next((item.name.strip() for item in options if item.code == code), None)


def _station_key(value: str | None) -> str:
    """车站比较只忽略首尾/内部空白和展示用“站”后缀，不做城市级模糊匹配。"""
    key = re.sub(r"\s+", "", str(value or "").strip())
    return key[:-1] if key.endswith("站") else key


def _filter_rows_by_station(rows: list[dict], from_name: str | None, to_name: str | None) -> list[dict]:
    """MCP 偶尔把站点代码放宽成全城结果；后端必须再次精确核对起终点。"""
    expected_from, expected_to = _station_key(from_name), _station_key(to_name)
    return [row for row in rows
            if (not expected_from or _station_key(row.get("from")) == expected_from)
            and (not expected_to or _station_key(row.get("to")) == expected_to)]


async def requery_train_segment(cache_key: str, segment_id: str, candidate_version: int,
                                criteria: TrainSearchCriteria, *,
                                save_card: Callable[[TrainMultiSegmentPayload], Awaitable[None]] | None = None,
                                ) -> TrainRequeryResult:
    """只替换当前段；旧版本、伪造车站和非法时间均不改缓存。"""
    cached = get_cached_payload(cache_key)
    if cached is None:
        return TrainRequeryResult(ok=False, code="SEGMENT_NOT_FOUND", msg="候选缓存已失效，请重新生成高铁卡片")
    segment = next((x for x in cached.segments if x.segment_id == segment_id), None)
    if segment is None:
        return TrainRequeryResult(ok=False, code="SEGMENT_NOT_FOUND", msg="该交通段不属于当前行程")
    if candidate_version != segment.candidate_version:
        return TrainRequeryResult(ok=False, code="STALE_CANDIDATE", msg="卡片候选已更新，请使用最新版本", segment=segment)
    start, end = criteria.departure_time_start, criteria.departure_time_end
    if not _valid_clock(start) or not _valid_clock(end) or (start and end and start >= end):
        return TrainRequeryResult(ok=False, code="INVALID_CRITERIA", msg="出发时间格式不正确，且开始时间必须早于结束时间")
    allowed_seats = set(_SEAT_PRIORITY) | {"商务座", "特等座"}
    if criteria.seat_type not in allowed_seats:
        return TrainRequeryResult(ok=False, code="INVALID_CRITERIA", msg="不支持该席别")
    from_codes = {x.code for x in segment.from_station_options}
    to_codes = {x.code for x in segment.to_station_options}
    if criteria.from_station_code and criteria.from_station_code not in from_codes:
        return TrainRequeryResult(ok=False, code="INVALID_STATION", msg=f"出发站不属于{segment.from_}")
    if criteria.to_station_code and criteria.to_station_code not in to_codes:
        return TrainRequeryResult(ok=False, code="INVALID_STATION", msg=f"到达站不属于{segment.to}")
    needs_query = bool(not segment.full_train_list or criteria.from_station_code or criteria.to_station_code or
                           segment.criteria.from_station_code or segment.criteria.to_station_code or
                           criteria.seat_type != segment.criteria.seat_type)
    if needs_query:
        tool = await _resolve_query_tool()
        if tool is None:
            return TrainRequeryResult(ok=False, code="QUERY_FAILED", msg="12306 数据源暂不可用", segment=segment)
        from_value = criteria.from_station_code or segment.from_
        to_value = criteria.to_station_code or segment.to
        from_name = _station_name(segment.from_station_options, criteria.from_station_code)
        to_name = _station_name(segment.to_station_options, criteria.to_station_code)
        app_logger.info(
            f"🚄 段级重查 {segment_id} 查询参数：date={segment.date} "
            f"from={from_value}({from_name or segment.from_}) to={to_value}({to_name or segment.to}) "
            f"seat={criteria.seat_type} time={start or '*'}~{end or '*'}"
        )
        try:
            raw = await tool.ainvoke({"date": segment.date, "fromStation": from_value, "toStation": to_value})
            raw_count = raw_ticket_row_count(raw)
            rows = parse_ticket_rows(raw)
            station_rows = _filter_rows_by_station(rows, from_name, to_name)
            full = _rows_to_options(station_rows, criteria.seat_type, 200)
        except Exception as exc:
            app_logger.warning(f"⚠️ 段级重查 {segment_id} 失败：{exc}")
            return TrainRequeryResult(ok=False, code="QUERY_FAILED", msg="12306 查询失败，旧候选已保留", segment=segment)
    else:
        full = list(segment.full_train_list or segment.train_list)
    matched = [x for x in full if (not start or x.startTime >= start) and (not end or x.startTime <= end)]
    available = [x for x in matched if ticket_available(x.ticketStatus)]
    if needs_query:
        app_logger.info(
            f"🚄 段级重查 {segment_id} 结果计数：原始={raw_count} 解析={len(rows)} "
            f"精确车站过滤后={len(station_rows)} 席别转换后={len(full)} "
            f"最终条件过滤后={len(matched)} 可购={len(available)}"
        )
    status = "OK" if available else ("NO_AVAILABLE_TICKET" if matched else "NO_MATCH")
    updated = segment.model_copy(update={"candidate_version": segment.candidate_version + 1,
        "criteria": criteria, "full_train_list": full, "train_list": matched[:10], "query_status": status,
        **({"queried_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")} if needs_query else {}),
        "query_message": "" if status == "OK" else ("条件内有班次但暂无可购买席位" if matched else "条件内没有匹配班次")})
    segments = [updated if item.segment_id == segment_id else item for item in cached.segments]
    if save_card is not None:
        await save_card(cached.model_copy(update={"segments": segments}))
    # 签名缓存和提交缓存共享这张卡片，历史保存成功后再一起发布候选。
    cached.segments = segments
    _PAYLOAD_CACHE.store(cached, cache_key)
    return TrainRequeryResult(ok=status == "OK", code=status, msg=updated.query_message or "已更新当前段候选", segment=updated)


# ==================== 提交：只检查选的是不是候选里的（不检查时间） ====================

def validate_train_submission(  # 提交时核对：只认 option_id
    payload: TrainSubmitPayload, cache_key: Optional[str] = None  # 用户提交的内容和缓存键
) -> TrainSubmitResult:  # 返回核对结果
    """核对提交的 segment_id 在不在、option_id 是不是这一段的候选；不比较任何时间"""
    cached = get_cached_payload(cache_key)  # 取当时推给用户的卡片
    if cached is None:                        # 还没查过就来提交：拦下，免得记下一趟不存在的车
        return TrainSubmitResult(  # 卡片不在了
            ok=False, code="NO_PAYLOAD",  # 结果码
            msg="尚无候选班次记录，请先获取班次卡片后再提交",  # 提示语
        )  # 返回写完了
    items = payload.segments  # 用户选的内容
    if not items:  # 什么都没选
        return TrainSubmitResult(  # 返回错误
            ok=False, code="EMPTY_SELECTION", msg="提交内容为空，至少要选择一段车次",  # 结果码和提示语
        )  # 返回写完了
    # 核对用 option_id（同一段里车次号可能重复，不能当标识）：没有 option_id 一律拦下让用户重选，
    # 不拿车次号去凑，免得悄悄记错车
    no_id = [f"{item.segment_id}·{item.trainNo or '未填写车次号'}"
             for item in items if not (item.option_id or "").strip()]  # 找缺 option_id 的选择
    if no_id:  # 有缺的
        return TrainSubmitResult(  # 返回错误
            ok=False, code="MISSING_OPTION_ID",  # 结果码
            msg=f"以下选择缺少车次标识（option_id）：{'、'.join(no_id)}；"  # 提示语
                f"请在卡片中重新选择后提交",  # 提示语接上一行
        )  # 返回写完了
    by_id = {seg.segment_id: seg for seg in cached.segments}  # 按段号建索引
    unknown = [item.segment_id for item in items if item.segment_id not in by_id]  # 找不存在的段号
    if unknown:  # 有不存在的
        return TrainSubmitResult(  # 返回错误
            ok=False, code="SEGMENT_NOT_FOUND",  # 结果码
            msg=f"不存在的行程段：{'、'.join(unknown)}；合法段为 {'、'.join(by_id)}",  # 提示语
        )  # 返回写完了
    versions = {item.segment_id: item.candidate_version for item in items}
    stale = [segment for segment in cached.segments
             if segment.segment_id in versions and versions[segment.segment_id] != segment.candidate_version]
    if stale:
        routes = "、".join(f"{segment.from_} → {segment.to}" for segment in stale)
        return TrainSubmitResult(ok=False, code="STALE_CANDIDATE",
                                 msg=f"{routes}的车次已更新，请重新确认这些行程段",
                                 updated_segments=stale)
    bad_train = [  # 找不在候选列表里的车次，防止前端乱传
        f"{item.segment_id}·{item.option_id}" for item in items  # 段号加车次，方便提示
        if item.option_id not in {t.option_id for t in by_id[item.segment_id].train_list}  # 选的编号不在这段的候选里
    ]  # 筛选写完了
    if bad_train:  # 有不合法的
        return TrainSubmitResult(  # 返回错误
            ok=False, code="TRAIN_NOT_FOUND",  # 结果码
            msg=f"以下车次不在该段候选列表中：{'、'.join(bad_train)}",  # 提示语
        )  # 返回写完了
    chosen = {item.segment_id for item in items}  # 用户选了哪些段
    # 这一段查不到车（卡片上是灰的）不算漏选，不然这一段根本没得选，
    #   用户永远选不全，就卡在交通步了。只有"有车却没选"才算没选全
    missing = [seg.segment_id for seg in cached.segments if seg.segment_id not in chosen]
    if missing:  # 有漏选
        return TrainSubmitResult(  # 返回错误
            ok=False, code="INCOMPLETE",  # 结果码
            msg=f"以下行程段尚未选择车次：{'、'.join(missing)}",  # 提示语
        )  # 返回写完了
    return TrainSubmitResult(  # 全部通过
        ok=True, code="OK",  # 结果码
        msg=f"已收到 {len(items)} 段选中车次，基础合法性校验通过（未做任何时间校验）",  # 提示语
        accepted=items,  # 确认下来的内容
    )  # 返回写完了


__all__ = [  # 对外公开的名字
    "TRAIN_MULTI_SEGMENT_SKILL",  # 卡片名字
    "build_train_multi_segment_payload",  # 查全部交通段
    "build_train_segment",  # 只查一段
    "get_cached_payload",  # 取缓存的卡片
    "train_score",  # 打分
    "validate_train_submission",  # 提交时核对
    "requery_train_segment",
]  # 列表写完了
