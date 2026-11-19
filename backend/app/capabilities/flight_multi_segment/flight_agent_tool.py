"""多段航班卡片的数据：同时查每一段的航班，拼成卡片要的数据；用户提交后核对选的对不对

和多段高铁一个思路：
  1. 数据是真的：用项目里已有的 VariFlight 航班工具（searchFlightsByDepArr），不写假数据；
  2. 几段同时查（asyncio.gather），总共只等最慢的那一段；
  3. 这里只负责拼数据：拿原文 → parse_flight_rows 解析 → 拼成 FlightMultiSegmentPayload；
  4. 不检查时间：不比较到达和起飞的先后，不逐段确认，也不锁票；
  5. 提交时只核对 segment_id、option_id 在不在候选里（option_id = 航班号-起飞时刻-到达机场）
"""
import asyncio  # asyncio：时刻表和票价一起查，各段也一起查
from typing import Any, Optional  # 类型提示

from langchain_core.tools import BaseTool  # 工具基类

from app.capabilities.base import PayloadCache  # 提交核对用的缓存
from app.capabilities.flight_multi_segment.flight_skill_schema import (  # 航班卡片的几个结构
    FlightLeg,  # FlightLeg（查询用的一段行程（有几段由行程决定，不写死））
    FlightMultiSegmentPayload,  # FlightMultiSegmentPayload（发给前端的完整卡片数据）
    FlightOption,  # FlightOption（发给前端的一班航班（flight_list 里的一项））
    FlightSegment,  # FlightSegment（发给前端的一段行程（segments 里的一项））
    FlightSubmitPayload,  # FlightSubmitPayload（前端提交的全部选择（每段都选好以后一次提交））
    FlightSubmitResult,  # FlightSubmitResult（提交的核对结果
)  # 日志写完了
from app.tools.mcp_parsers import (  # 解析器里的机场码表、票价参数和解析函数
    # _CITY_AIRPORT；_CITY_IATA
    _CITY_AIRPORT, _CITY_IATA, FLIGHT_PRICE_PARAMS, flight_price_args, parse_flight_prices, parse_flight_rows,
)  # 日志写完了
from app.tools.mcp_tools import get_flight_tools  # 取航班工具
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 查询工具找一次就存起来，几段同时查时共用同一个工具
_QUERY_TOOL: Optional[BaseTool] = None

# 最近一次发给前端的候选：提交时就拿它来核对（前端显示的就是这一份）
# 按 cache_key 分开存（交通步传的是会话 id），几个会话同时用也不会互相覆盖
_PAYLOAD_CACHE: PayloadCache[FlightMultiSegmentPayload] = PayloadCache("flight")

# 查航班时刻的工具名
_FLIGHT_QUERY_TOOL_NAME = "searchflightsbydeparr"

# 票价工具：searchFlightsByDepArr 查的是航班时刻（时间、机型、准点率），一个票价字段都没有，
#   票价要问 getFlightPriceByCities（样本见 tests/fixtures/mcp_samples/）。以前还会去找 searchFlightItineraries，
#   它的参数和返回格式都不一样，解析不了，后来去掉了
_PRICE_TOOL_NAMES = ("getflightpricebycities",)
_PRICE_TOOL: Optional[BaseTool] = None  # 票价工具，第一次用时才找
_PRICE_TOOL_RESOLVED = False      # 找过就不再找（找不到也只警告一次）


# 取缓存的卡片，提交核对用
def get_cached_payload(cache_key: Optional[str] = None) -> Optional[FlightMultiSegmentPayload]:
    """取这个会话最近一次发给前端的候选（提交时核对用），没有就返回 None"""
    return _PAYLOAD_CACHE.get(cache_key)  # 按会话取


async def _resolve_query_tool() -> Optional[BaseTool]:  # 找查时刻表的工具
    """找到查航班时刻的工具 searchFlightsByDepArr，找不到返回 None（调用方把这段当空的）"""
    global _QUERY_TOOL  # 要改模块级变量，声明一下
    if _QUERY_TOOL is not None:  # 之前找到过
        return _QUERY_TOOL  # 直接用
    for item in await get_flight_tools():  # 遍历航班工具
        if item.name.lower() == _FLIGHT_QUERY_TOOL_NAME:  # 名字对上了
            _QUERY_TOOL = item  # 存起来
            app_logger.info(f"✈️ flight_multi_segment 复用航班工具：{item.name}")  # 记一条
            return _QUERY_TOOL  # 交回工具
    # 没找到
    app_logger.warning("⚠️ flight_multi_segment 未找到航班查询工具（searchFlightsByDepArr）")
    return None  # 返回 None


async def _resolve_price_tool() -> Optional[BaseTool]:  # 找查票价的工具
    """找到查票价的工具，找不到返回 None（这段只是没价格，卡片照样显示时刻）"""
    global _PRICE_TOOL, _PRICE_TOOL_RESOLVED  # 要改两个模块级变量，声明一下
    if _PRICE_TOOL_RESOLVED:  # 已经找过一次，有没有都不再找
        return _PRICE_TOOL  # 直接返回结果
    _PRICE_TOOL_RESOLVED = True  # 记下找过了
    tools = await get_flight_tools()  # 取航班工具
    for name in _PRICE_TOOL_NAMES:                 # 按候选名字的顺序找，先找到哪个用哪个
        for item in tools:  # 每个工具都看
            if item.name.lower() == name:  # 名字对上了
                _PRICE_TOOL = item  # 存起来
                app_logger.info(  # 记一条
                    f"💰 flight_multi_segment 票价工具：{item.name} "  # 工具名
                    f"（入参 schema：{_schema_props(item)}）"  # 它要的参数，排查接口变化时看
                )  # 日志写完了
                return _PRICE_TOOL  # 交回工具
    app_logger.warning(  # 没找到
        f"⚠️ flight_multi_segment 未找到票价工具（已试 {_PRICE_TOOL_NAMES}；"  # 试过哪些名字
        f"当前航班工具：{[t.name for t in tools]}），本次票价留空"  # 现有哪些工具；票价只是留空，不影响时刻表
    )  # 日志写完了
    return None  # 返回 None


def _schema_props(tool: BaseTool) -> list[str]:  # 取工具声明的参数名
    """取工具声明的参数名（MCP 工具的 args_schema 是一个 JSON Schema 字典）"""
    schema = tool.args_schema if isinstance(tool.args_schema, dict) else {}  # 取参数说明
    return list((schema.get("properties") or {}).keys())  # 交回参数名


async def _query_leg_prices(  # 查一段的票价，任何失败都当没价格
    tool: Optional[BaseTool], segment_id: str, leg: "FlightLeg", travel_date: str  # 票价工具、段号、这段的参数、日期
) -> tuple[dict[str, float], float]:  # 返回 航班号→价格 和 航线最低价
    """查一段航线的票价 → (按航班号的票价表, 这条航线的最低价)；出任何错都返回 ({}, 0.0)

    工具由调用方传进来：几段同时查时只找一次工具，大家共用；传 None 表示没有票价工具，这段就没价格
    """
    if tool is None:  # 没有票价工具
        return {}, 0.0  # 价格全空
    # 票价接口要的是城市码，时刻表要的是机场码，两张表别混了
    dep, arr = _CITY_IATA.get(leg.from_), _CITY_IATA.get(leg.to)
    if not dep or not arr:  # 没城市码
        app_logger.warning(  # 记一条
            # 哪一段
            f"⚠️ flight_multi_segment {segment_id}（{leg.from_}→{leg.to}）无城市码，跳过票价查询"
        )  # 日志写完了
        return {}, 0.0  # 价格全空，宁可不写也不猜
    args = flight_price_args(tool, travel_date, dep, arr)  # 按工具声明拼参数
    if args is None:  # 参数对不上，说明接口改了
        app_logger.warning(  # 记一条
            # 提醒重新录样本
            f"⚠️ 票价工具 {tool.name} 的参数不是 {FLIGHT_PRICE_PARAMS}（声明的是 {_schema_props(tool)}），"
            # 提示语接上一行
            f"服务端可能改了接口：本段票价留空。重新录一次样本（tools/record_mcp_samples.py）再改"
        )  # 日志写完了
        return {}, 0.0  # 价格全空，宁可不写也不猜
    try:  # 查询可能失败
        raw = await tool.ainvoke(args)  # 调票价工具
    except Exception as exc:      # 票价查失败也不能影响时刻表：卡片照样出，只是没价格
        app_logger.warning(f"⚠️ flight_multi_segment {segment_id} 票价查询异常：{exc}")  # 记一条
        return {}, 0.0  # 价格全空
    by_flight, lowest = parse_flight_prices(raw)  # 解析票价
    app_logger.info(  # 记一条
        f"💰 flight_multi_segment {segment_id} {leg.from_}→{leg.to} 票价："  # 查到了多少班
        f"{len(by_flight)} 班有价，航线最低 {lowest or '—'}"  # 航线最低价
    )  # 日志写完了
    return by_flight, lowest  # 交回票价


def _duration(dep: str, arr: str) -> str:  # 由起降时间算飞行时长
    """按起飞和到达时刻算历时 HH:mm；跨天或者缺数据（到达早于起飞）就空着，不编"""
    try:  # 格式可能不对
        dh, dm = (int(x) for x in dep.split(":"))  # 拆起飞时间
        ah, am = (int(x) for x in arr.split(":"))  # 拆到达时间
    except Exception:  # 格式不对
        return ""  # 算不出就空着
    minutes = (ah * 60 + am) - (dh * 60 + dm)  # 到达减起飞，单位分钟
    if minutes <= 0:            # 跨天或者解析不出来：空着，不猜
        return ""  # 跨天的先不算，空着
    return f"{minutes // 60:02d}:{minutes % 60:02d}"  # 两位小时、两位分钟


def option_id_of(row: dict) -> str:  # 生成候选的编号，提交时靠它核对
    """一段里每一班航班的唯一标识：航班号-起飞时刻-到达机场（光用航班号不够唯一）"""
    return f"{row.get('code')}-{row.get('dep')}-{row.get('to')}"  # 航班号、起飞时间、到达机场拼起来


def flight_score(minutes: int, price: float) -> float:  # 打分：越小越好，飞行时间加票价
    """给一班航班打分（越低越好）：飞行分钟 + 票价/10；票价不知道的按 3000 元算，排在有价格的后面

    状态机的卡片、自动代选和快速通道都用这个函数，口径和高铁的 train_score 一样（1 分 ≈ 1 分钟）
    """
    return float(minutes or 180) + (float(price) / 10 if float(price) > 0 else 300.0)  # 没时长按 180 分钟；没价格按 300 分，排到有价的后面


def flight_option_score(o: "FlightOption") -> float:  # 给卡片候选打分
    """卡片上排候选、自动代选用的分：飞行分钟 + 票价/10，价格未知的排在有价格的后面"""
    from app.capabilities.base import duration_to_minutes  # 放函数里 import
    return flight_score(duration_to_minutes(o.duration), float(o.price))  # 飞行时间换算成分钟再打分


def _rows_to_options(  # 把解析出来的航班转成卡片候选
    rows: list[dict], limit: int, prices: Optional[dict[str, float]] = None  # 航班列表、数量上限、价格表
) -> list[FlightOption]:  # 返回候选列表
    """航班原始数据 → FlightOption，取 limit 班给卡片

    价格只有一个来源：票价接口按航班号给的价格；没有就是 0，前端显示"价格待定"，不编。
    （时刻表接口不带票价，以前这里还先看"时刻表那一行自带的票价"，样本里一班都没有，删了）
    取哪几班和高铁一样：合理时间、综合分低的优先，再按起飞时间排（见 base/selection.py）
    """
    from app.capabilities.base.selection import shortlist  # 放函数里 import
    table = prices or {}  # 没价格表就用空字典
    options = [FlightOption(  # 每班建一个候选
        flight_no=row.get("code") or "",  # 航班号
        dep_time=row.get("dep") or "",  # 起飞时间
        arr_time=row.get("arr") or "",  # 到达时间
        dep_airport=row.get("from") or "",  # 起飞机场
        arr_airport=row.get("to") or "",  # 到达机场
        price=float(table.get(str(row.get("code") or "").upper(), 0) or 0),  # 按航班号对价格，对不上就是 0，前端显示"待定"
        duration=_duration(row.get("dep") or "", row.get("arr") or ""),  # 飞行时长
        option_id=option_id_of(row),  # 提交核对用的编号
    ) for row in rows]  # 候选写完了
    return shortlist(options, lambda o: o.dep_time, flight_option_score, limit)  # 挑出要显示的几班


async def _query_one_leg(  # 查一段：时刻表和票价一起查
    query_tool: BaseTool, price_tool: Optional[BaseTool],  # 查询工具和票价工具
    segment_id: str, leg: FlightLeg, limit: int  # 段号、这段的参数、数量上限
) -> FlightSegment:  # 返回这一段的卡片数据
    """查一段的航班（由 asyncio.gather 几段一起调）；出任何错都返回空的 flight_list，不抛"""
    travel_date = (leg.travel_date or "").strip()  # 这段的日期
    # 城市先换成机场码；没有机场码的城市不查、不猜
    dep, arr = _CITY_AIRPORT.get(leg.from_), _CITY_AIRPORT.get(leg.to)
    if not dep or not arr:      # 城市没收录机场码：不查，这一段为空
        app_logger.warning(  # 记一条
            # 哪一段没机场码
            f"⚠️ flight_multi_segment {segment_id}（{leg.from_}→{leg.to}）无机场码，跳过查询"
        )  # 日志写完了
        return FlightSegment(  # 返回这一段的数据
            segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
            date=travel_date, flight_list=[],  # 日期，候选是空的
        )  # 返回写完了
    # 时刻表和票价一起查（票价是另一个接口，一个查完再查另一个，每段要多等一倍时间）；
    #   return_exceptions=True：票价出错也不影响时刻表，卡片照样出，只是没价格
    schedule_raw, price_pair = await asyncio.gather(
        query_tool.ainvoke({"date": travel_date, "dep": dep, "arr": arr}),  # 查时刻表
        _query_leg_prices(price_tool, segment_id, leg, travel_date),  # 查票价
        return_exceptions=True,  # 一个出错不影响另一个，异常当结果返回
    )  # 等两个都结束
    if isinstance(schedule_raw, Exception):  # 一段失败不影响其他段，前端把空的那段显示成灰色
        app_logger.warning(  # 记一条
            # 哪一段出错了
            f"⚠️ flight_multi_segment {segment_id}（{leg.from_}→{leg.to}）查询异常：{schedule_raw}"
        )  # 日志写完了
        return FlightSegment(  # 返回这一段的数据
            segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
            date=travel_date, flight_list=[],  # 日期，候选是空的
        )  # 返回写完了
    by_flight, lowest = ({}, 0.0) if isinstance(price_pair, Exception) else price_pair  # 票价出错就当没价格，时刻表照样出卡片
    rows = parse_flight_rows(schedule_raw)  # 解析时刻表
    options = _rows_to_options(rows, limit, by_flight)  # 转成候选，配上价格
    priced = sum(1 for o in options if o.price > 0)  # 数有价格的有几班
    app_logger.info(  # 记一条
        f"✈️ flight_multi_segment {segment_id} {leg.from_}→{leg.to} {travel_date} "  # 哪一段
        f"解析 {len(rows)} 班 → 取 {len(options)} 班（{priced} 班有票价）"  # 解析多少、取多少、有价多少
    )  # 日志写完了
    return FlightSegment(  # 返回这一段的数据
        segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
        date=travel_date, flight_list=options,  # 日期和候选
        # 这一段的参考价：票价接口只给了"XX 元起"时放在这里，不能挨个填到每一班上（那就是编了）
        low_price=lowest,
    )  # 返回写完了


async def build_flight_multi_segment_payload(  # 查全部航段，拼成一张卡片
    legs: list[Any],  # 各段的参数
    max_options_per_leg: int = 10,  # 每段最多几班
    cache_key: Optional[str] = None,  # 缓存键，用会话 id
) -> FlightMultiSegmentPayload:  # 返回卡片数据
    """同时查全部段，拼成卡片要的数据，并存一份给提交时核对（不是工具，代码直接调）

    legs 有几段就查几段；日期是空的就原样空着让前端显示，不推算、不检查先后。
    数据源用不了、解析出来是空的，就返回空的段，不抛异常打断对话。
    cache_key 一般传会话 id，保证提交时核对的是这个会话自己的候选
    """
    try:  # 入参可能不合法
        # 统一成 FlightLeg
        parsed = [leg if isinstance(leg, FlightLeg) else FlightLeg.model_validate(leg) for leg in legs]
    except Exception as exc:  # 不合法
        app_logger.warning(f"⚠️ flight_multi_segment 入参不合法，已降级为空 payload：{exc}")  # 记一条
        return FlightMultiSegmentPayload(segments=[])  # 返回空卡片，不抛异常
    if not parsed:  # 没有航段
        return FlightMultiSegmentPayload(segments=[])  # 返回空卡片
    query_tool = await _resolve_query_tool()  # 找时刻表工具
    if query_tool is None:                   # 数据源用不了：返回空的段，不抛错
        empty = FlightMultiSegmentPayload(segments=[  # 工具没有：每段都给空的
            FlightSegment(segment_id=f"s{i}", from_=leg.from_, to=leg.to,  # 段号和起止站
                          date=(leg.travel_date or "").strip(), flight_list=[])  # 日期，候选是空的
            for i, leg in enumerate(parsed, 1)  # 每一段
        ])  # 卡片写完了
        _PAYLOAD_CACHE.store(empty, cache_key)  # 提交核对也要这份
        return empty  # 返回空卡片
    price_tool = await _resolve_price_tool()   # 票价工具也只找一次，几段共用
    segments = await asyncio.gather(*[     # 几段同时查，不是一段一段查
        _query_one_leg(query_tool, price_tool, f"s{index}", leg, max_options_per_leg)  # 每段建一个查询
        for index, leg in enumerate(parsed, 1)  # 段号从 s1 开始
    ])  # 等全部查完
    payload = FlightMultiSegmentPayload(segments=list(segments))  # 拼成整张卡片
    _PAYLOAD_CACHE.store(payload, cache_key)  # 存一份，提交时核对"选的这班存不存在"
    return payload  # 交回卡片


# ==================== 提交：只检查选的是不是候选里的（不检查时间） ====================
def validate_flight_submission(  # 定义函数 validate_flight_submission：收 payload、cache_key，返回 FlightSubmitResult
    payload: FlightSubmitPayload, cache_key: Optional[str] = None  # 用户提交的内容和缓存键
) -> FlightSubmitResult:  # 返回核对结果
    """核对提交的 segment_id 在不在、option_id 是不是这一段的候选；不比较任何时间"""
    cached = get_cached_payload(cache_key)  # 取当时推给用户的卡片
    if cached is None:                        # 还没查过航班就来提交：拦下，免得记下一班不存在的航班
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="NO_PAYLOAD",  # 参数：ok、code
            msg="后端尚无候选航班记录，请先在交通步重新查询航班后再提交",  # 提示语
        )  # 日志写完了
    items = payload.segments  # 用户选的内容
    if not items:  # 什么都没选
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="EMPTY_SELECTION", msg="提交内容为空，至少要选择一段航班",  # 参数：ok、code、msg
        )  # 日志写完了
    no_id = [f"{item.segment_id}·{item.flight_no or '未填写航班号'}"  # 找缺 option_id 的选择
             for item in items if not (item.option_id or "").strip()]  # 只看 option_id，航班号只是用来提示
    if no_id:  # 有缺的
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="MISSING_OPTION_ID",  # 参数：ok、code
            msg=f"以下选择缺少航班标识（option_id）：{'、'.join(no_id)}；"  # 提示消息：拼好的文字「以下选择缺少航班…」
                f"请在卡片中重新选择后提交",  # 文字接上一行（相邻字符串 Python 会自动拼起来）
        )  # 日志写完了
    by_id = {seg.segment_id: seg for seg in cached.segments}  # 按段号建索引
    unknown = [item.segment_id for item in items if item.segment_id not in by_id]  # 找不存在的段号
    if unknown:  # 有不存在的
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="SEGMENT_NOT_FOUND",  # 参数：ok、code
            msg=f"不存在的行程段：{'、'.join(unknown)}；合法段为 {'、'.join(by_id)}",  # 提示消息：拼好的文字「不存在的行程段：」
        )  # 日志写完了
    bad_flight = [  # 找不在候选列表里的航班，防止前端乱传
        f"{item.segment_id}·{item.option_id}" for item in items  # 段号加编号，方便提示
        if item.option_id not in {f.option_id for f in by_id[item.segment_id].flight_list}  # 选的编号不在这段的候选里
    ]  # 筛选写完了
    if bad_flight:  # 有不合法的
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="FLIGHT_NOT_FOUND",  # 参数：ok、code
            msg=f"以下航班不在该段候选列表中：{'、'.join(bad_flight)}",  # 提示消息：拼好的文字「以下航班不在该段…」
        )  # 日志写完了
    chosen = {item.segment_id for item in items}  # 用户选了哪些段
    # 这一段查不到航班（卡片上是灰的）不算漏选，不然这一段根本没得选，
    #   用户永远选不全，就卡在交通步了。只有"有航班却没选"才算没选全
    missing = [seg.segment_id for seg in cached.segments
               if seg.segment_id not in chosen and seg.flight_list]  # 没选，而且这段本来有候选，才算漏选
    if missing:  # 有漏选
        return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
            ok=False, code="INCOMPLETE",  # 参数：ok、code
            msg=f"以下行程段尚未选择航班：{'、'.join(missing)}",  # 提示消息：拼好的文字「以下行程段尚未选…」
        )  # 日志写完了
    return FlightSubmitResult(  # 建 FlightSubmitResult 对象返回
        ok=True, code="OK",  # 参数：ok、code
        msg=f"已收到 {len(items)} 段选中航班，基础合法性校验通过（未做任何时间校验）",  # 提示消息：拼好的文字「已收到」
        accepted=items,  # 确认下来的内容：items
    )  # 日志写完了

# ==================== 给 Agent 调用的两个工具 ====================


__all__ = [  # 对外公开的名字
    "build_flight_multi_segment_payload",  # 查全部航段
    "get_cached_payload",  # 取缓存的卡片
    "validate_flight_submission",  # 提交时核对
]  # 列表写完了