"""多段自驾卡片的数据：同时查每一段的驾车路线，拼成卡片要的数据；用户提交后核对一下

和多段航班一个思路：
  1. 数据是真的：用项目里已有的高德驾车工具（maps_direction_driving），不写假数据；
  2. 几段同时查（asyncio.gather），总共只等最慢的那一段；
  3. 这里只负责拼数据：拿原文 → parse_driving_rows 解析 → 拼成 DrivingMultiSegmentPayload；
  4. 用户只需确认：每段只取高德默认的那条路线，不能挑策略，也不检查时间和路线；
  5. 提交时只核对 segment_id 在不在、段全不全（没有班次号、路线策略可核对）
"""
import asyncio  # asyncio：各段一起查
from typing import Any, Optional  # 类型提示

from langchain_core.tools import BaseTool  # 工具基类

from app.capabilities.base import PayloadCache  # 提交核对用的缓存
from app.capabilities.driving_multi_segment.driving_skill_schema import (  # 自驾卡片的几个结构
    DrivingLeg,  # DrivingLeg（查询用的一段行程（有几段由行程决定，不写死））
    DrivingMultiSegmentPayload,  # DrivingMultiSegmentPayload（发给前端的完整卡片数据）
    DrivingSegment,  # DrivingSegment（发给前端的一段行程（segments 里的一项））
    DrivingSubmitPayload,  # DrivingSubmitPayload（前端提交的全部确认
    DrivingSubmitResult,  # DrivingSubmitResult（提交的核对结果
)  # 这一段写完了
from app.tools.mcp_parsers import _CITY_COORD, parse_driving_rows  # 城市坐标表和解析函数
from app.tools.mcp_tools import get_driving_tools  # 取自驾工具
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 查询工具找一次就存起来，几段同时查时共用同一个工具
_QUERY_TOOL: Optional[BaseTool] = None

# 最近一次发给前端的候选：提交时就拿它来核对（前端显示的就是这一份）
# 按 cache_key 分开存（交通步传会话 id），几个会话同时用也不会互相覆盖
_PAYLOAD_CACHE: PayloadCache[DrivingMultiSegmentPayload] = PayloadCache("driving")

# 查驾车路线的工具名（和 get_driving_tools 用的关键词一样）
_DRIVING_QUERY_TOOL_NAME = "maps_direction_driving"


# 取缓存的卡片，提交核对用
def get_cached_payload(cache_key: Optional[str] = None) -> Optional[DrivingMultiSegmentPayload]:
    """取这个会话最近一次发给前端的候选（提交时核对用），没有就返回 None"""
    return _PAYLOAD_CACHE.get(cache_key)  # 按会话取


async def _resolve_query_tool() -> Optional[BaseTool]:  # 找高德的驾车工具
    """找到驾车路线工具 maps_direction_driving，找不到返回 None（调用方把这段当空的）"""
    global _QUERY_TOOL  # 要改模块级变量，声明一下
    if _QUERY_TOOL is not None:  # 之前找到过
        return _QUERY_TOOL  # 直接用
    for item in await get_driving_tools():  # 遍历自驾工具
        if _DRIVING_QUERY_TOOL_NAME in item.name.lower():  # 名字对上了
            _QUERY_TOOL = item  # 存起来
            app_logger.info(f"🚗 driving_multi_segment 复用驾车工具：{item.name}")  # 记一条
            return _QUERY_TOOL  # 交回工具
    # 没找到
    app_logger.warning("⚠️ driving_multi_segment 未找到驾车路线工具（maps_direction_driving）")
    return None  # 返回 None


def _empty_segment(segment_id: str, leg: DrivingLeg) -> DrivingSegment:  # 造一个查不到的空段
    """查不到、或者城市解析不出来时用的空段（ok=False，前端显示成灰色；不编数字）"""
    return DrivingSegment(  # 建一段
        segment_id=segment_id, from_=leg.from_, to=leg.to,  # 段号和起止站
        date=(leg.travel_date or "").strip(), ok=False,  # 日期，ok=False 表示没查到
    )  # 这一段写完了

async def _query_one_leg(  # 查一段路线，失败只影响这一段
    query_tool: BaseTool, segment_id: str, leg: DrivingLeg  # 查询工具、段号、这段的参数
) -> DrivingSegment:  # 返回这一段的卡片数据
    """查一段的驾车路线（由 asyncio.gather 几段一起调）；出任何错都返回空段，不抛"""
    travel_date = (leg.travel_date or "").strip()  # 这段的日期
    frm, to = (leg.from_ or "").strip(), (leg.to or "").strip()  # 起止城市
    if not frm or not to:                       # 没有城市名：不查，这一段为空
        app_logger.warning(f"⚠️ driving_multi_segment {segment_id} 城市名缺失，跳过查询")  # 记一条
        return _empty_segment(segment_id, leg)  # 返回空段
    # 表里有的城市用中心坐标；没有的就直接传城市名试试（高德不认就算查询失败，这一段为空）
    origin, dest = _CITY_COORD.get(frm, frm), _CITY_COORD.get(to, to)
    try:  # 调高德可能失败
        raw = await query_tool.ainvoke({"origin": origin, "destination": dest})  # 传起点和终点
    except Exception as exc:                    # 一段失败不影响其他段，前端把空的那段显示成灰色
        app_logger.warning(  # 记一条
            f"⚠️ driving_multi_segment {segment_id}（{frm}→{to}）查询异常：{exc}"  # 哪一段
        )  # 日志写完了
        return _empty_segment(segment_id, leg)  # 返回空段
    row = parse_driving_rows(raw)  # 解析路线
    if not row:                                 # 一个字段都没解析出来：这一段为空（ok=False）
        app_logger.warning(  # 记一条
            f"⚠️ driving_multi_segment {segment_id}（{frm}→{to}）返回无法解析，降级为空段"  # 哪一段解析不了
        )  # 日志写完了
        return _empty_segment(segment_id, leg)  # 返回空段
    segment = DrivingSegment(  # 建这一段的数据
        segment_id=segment_id, from_=frm, to=to, date=travel_date, ok=True,  # 段号、起止站、日期
        distance_km=float(row.get("distance_km") or 0),  # 距离
        duration_text=str(row.get("duration_text") or ""),  # 耗时
        summary=str(row.get("summary") or ""),  # 路段说明
    )  # 这一段写完了
    app_logger.info(  # 记一条
        f"🚗 driving_multi_segment {segment_id} {frm}→{to} "  # 哪一段
        f"解析：{segment.distance_km}km / {segment.duration_text or '—'}"  # 距离和耗时
    )  # 日志写完了
    return segment  # 交回这一段


async def build_driving_multi_segment_payload(  # 查全部交通段，拼成一张卡片
    legs: list[Any],  # 各段的参数
    cache_key: Optional[str] = None,  # 缓存键，用会话 id
) -> DrivingMultiSegmentPayload:  # 返回卡片数据
    """同时查全部段，拼成卡片要的数据，并存一份给提交时核对（不是工具，代码直接调）

    legs 有几段就查几段；每段只取高德默认的那一条路线（用户只需确认，不能挑）。
    数据源用不了、解析出来是空的，就返回空的段，不抛异常打断对话。
    cache_key 一般传会话 id，保证提交时核对的是这个会话自己的候选
    """
    try:  # 入参可能不合法
        # 统一成 DrivingLeg
        parsed = [leg if isinstance(leg, DrivingLeg) else DrivingLeg.model_validate(leg) for leg in legs]
    except Exception as exc:  # 不合法
        # 记一条
        app_logger.warning(f"⚠️ driving_multi_segment 入参不合法，已降级为空 payload：{exc}")
        return DrivingMultiSegmentPayload(segments=[])  # 返回空卡片
    if not parsed:  # 没有交通段
        return DrivingMultiSegmentPayload(segments=[])  # 返回空卡片
    query_tool = await _resolve_query_tool()  # 找驾车工具
    if query_tool is None:                      # 数据源用不了：返回空的段，不抛错
        empty = DrivingMultiSegmentPayload(segments=[  # 工具没有：每段都给空的
            _empty_segment(f"s{i}", leg) for i, leg in enumerate(parsed, 1)  # 每一段
        ])  # 卡片写完了
        _PAYLOAD_CACHE.store(empty, cache_key)  # 提交核对也要这份
        return empty  # 返回空卡片
    segments = await asyncio.gather(*[        # 几段同时查，不是一段一段查
        _query_one_leg(query_tool, f"s{index}", leg)  # 每段建一个查询
        for index, leg in enumerate(parsed, 1)  # 段号从 s1 开始
    ])  # 等全部查完
    payload = DrivingMultiSegmentPayload(segments=list(segments))  # 拼成整张卡片
    _PAYLOAD_CACHE.store(payload, cache_key)  # 存一份，提交时核对段在不在
    return payload  # 交回卡片


# ==================== 提交：只检查段在不在、全不全（没有可选的策略和时间可检查） ====================

def validate_driving_submission(  # 提交时核对
    payload: DrivingSubmitPayload, cache_key: Optional[str] = None  # 用户提交的内容和缓存键
) -> DrivingSubmitResult:  # 返回核对结果
    """只是确认：核对 segment_id 在不在、每段都确认了没有；不检查时间和路线"""
    cached = get_cached_payload(cache_key)  # 取当时推给用户的卡片
    if cached is None:                          # 还没查过路线就来提交：拦下，免得记下不存在的段
        return DrivingSubmitResult(  # 建 DrivingSubmitResult 对象返回
            ok=False, code="NO_PAYLOAD",  # 参数：ok、code
            msg="后端尚无自驾候选路线记录，请先在交通步重新查询路线后再提交",  # 提示语
        )  # 这一段写完了
    items = payload.segments  # 用户确认的内容
    if not items:  # 什么都没确认
        return DrivingSubmitResult(  # 建 DrivingSubmitResult 对象返回
            ok=False, code="EMPTY_SELECTION", msg="提交内容为空，至少要确认一段自驾路线",  # 参数：ok、code、msg
        )  # 这一段写完了
    by_id = {seg.segment_id: seg for seg in cached.segments}  # 按段号建索引
    unknown = [item.segment_id for item in items if item.segment_id not in by_id]  # 找不存在的段号
    if unknown:  # 有不存在的
        return DrivingSubmitResult(  # 建 DrivingSubmitResult 对象返回
            ok=False, code="SEGMENT_NOT_FOUND",  # 参数：ok、code
            msg=f"不存在的行程段：{'、'.join(unknown)}；合法段为 {'、'.join(by_id)}",  # 提示消息：拼好的文字「不存在的行程段：」
        )  # 这一段写完了
    chosen = {item.segment_id for item in items}  # 用户确认了哪些段
    # 这一段查不到路线（卡片上是灰的）不算漏选，不然这一段根本没得确认，
    #   用户永远确认不全，就卡在交通步了。只有"有路线却没确认"才算没选全
    missing = [seg.segment_id for seg in cached.segments
               if seg.segment_id not in chosen and seg.ok]  # 没确认，而且这段查到了路线，才算漏了
    if missing:  # 有漏的
        return DrivingSubmitResult(  # 建 DrivingSubmitResult 对象返回
            ok=False, code="INCOMPLETE",  # 参数：ok、code
            msg=f"以下行程段尚未确认路线：{'、'.join(missing)}",  # 提示消息：拼好的文字「以下行程段尚未确…」
        )  # 这一段写完了
    return DrivingSubmitResult(  # 建 DrivingSubmitResult 对象返回
        ok=True, code="OK",  # 参数：ok、code
        # 提示消息：拼好的文字「已收到」
        msg=f"已收到 {len(items)} 段自驾路线确认，基础合法性校验通过（未做任何时间/路线校验）",
        accepted=items,  # 确认下来的内容：items
    )  # 这一段写完了


__all__ = [  # 对外公开的名字
    "build_driving_multi_segment_payload",  # 查全部交通段
    "get_cached_payload",  # 取缓存的卡片
    "validate_driving_submission",  # 提交时核对
]  # 列表写完了