"""多段住宿卡片的数据：同时查每座城的酒店，拼成卡片要的数据；用户提交后核对选的对不对

和多段高铁一个思路：
  1. 数据是真的：用项目里已有的酒店 MCP 工具（searchHotels / find-hotels），不写假数据；
  2. 几段同时查（asyncio.gather），总共只等最慢的那一段；
  3. 每段单独解析、单独决定模式：同一张卡片里，第 1 座城可以是门店、第 2 座城可以是品牌；
  4. 候选编号在一段里唯一：{segment_id}-{序号}（h1-1、b2-3），几段之间不会撞号；
  5. 某段查失败或者解析不出门店，只有这一段改成给品牌，其他段照常，对话不会卡住；
  6. 提交时只核对：段在不在、模式对不对、编号是不是候选里的、每段都选了没有。不检查日期
"""
import asyncio  # asyncio：每座城一起查
import json  # json：读取酒店 MCP 的 nextPageToken
from typing import Any, Optional  # 类型提示

from langchain_core.tools import BaseTool  # 工具基类

# 怎么找工具、怎么拼参数、怎么解析、查不到时给什么品牌，都在同包的 hotel_parser.py 里（全项目只有一份）；
# 这里只管：几段同时查、给每段的候选编号、提交时核对
from app.capabilities.base import PayloadCache
from app.capabilities.hotel_multi_segment.hotel_parser import (  # 解析和兼容层里的几个函数
    brand_fallback,  # 查不到时给品牌候选
    build_args,  # 拼查询参数
    hotels_from_raw,  # 把原文解析成候选
    resolve_hotel_tool,  # 找酒店工具
    stay_nights,  # 算住几晚
)  # 导入写完了
from app.capabilities.hotel_multi_segment.hotel_skill_schema import (  # 住宿卡片的几个结构
    HOTEL_MULTI_SEGMENT_SKILL,  # 卡片名字
    HotelMultiSegmentItem,  # 一站的卡片数据
    HotelMultiSegmentPayload,  # 整张卡片
    HotelMultiSegmentSubmitPayload,  # 提交的内容
    HotelMultiSegmentSubmitResult,  # 提交的结果
    HotelSegmentInput,  # 一站的查询参数
    HotelSubmitSelection,  # 一站的选择
)  # 导入写完了
from app.tools.mcp_parsers import mcp_text  # 把 MCP content 统一成 JSON 文本
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 最近一次发给前端的候选：提交时就拿它来核对（前端显示的就是这一份）
# 按 cache_key 分开存（一般传会话 id），几个会话同时用也不会互相覆盖
_PAYLOAD_CACHE: PayloadCache[HotelMultiSegmentPayload] = PayloadCache("hotel")


# 取缓存的卡片，提交核对用
def get_cached_payload(cache_key: Optional[str] = None) -> Optional[HotelMultiSegmentPayload]:
    """取这个会话最近一次发给前端的候选（提交时核对用），没有就返回 None"""
    return _PAYLOAD_CACHE.get(cache_key)  # 按会话取


# 价格低于这个数就当不真实：接口偶尔会返回"14元/晚"这种价格
_MIN_HOTEL_PRICE = 25.0

# 价格和星级会在当前住宿段（同一城市、同一入住/离店日期）内部归一化，不能跨城市比较。
_TIER_WEIGHTS: dict[str, tuple[float, float]] = {
    "经济型": (0.8, 0.2),
    "舒适型": (0.5, 0.5),
    "高端豪华": (0.2, 0.8),
    "星级酒店": (0.2, 0.8),  # 兼容旧 checkpoint
}
_MAX_FALLBACK_PAGES = 3
_FALLBACK_ENOUGH = 5


def hotel_rank(price: float, score: float) -> tuple:  # 酒店排序：越小越靠前
    """不限/民宿等无分档权重场景的兼容排序（越小越好）。

    价格低得离谱的排最后；评分 4.5 以上的按价格从低到高；评分不到 4.5 的按评分从高到低，同分挑便宜的。
    经济、舒适和高端默认排序走 _tier_sorted；显式“便宜点/品质升级”走 _filter_and_sort 的优先分支。
    """
    if float(price) < _MIN_HOTEL_PRICE:  # 价格低得离谱，排最后
        return (2, 1, float("inf"), float(price))  # 第一项最大
    if float(score) <= 0:  # 0 星是数据缺失，不当成真实低星参与数值比较
        return (1, 1, 0.0, float(price))
    if float(score) >= 4.5:  # 评分够高
        return (0, 0, float(price), 0.0)  # 高分里选便宜的
    return (1, 0, -float(score), float(price))  # 其余按评分从高到低，再看价格


def _normalized_cost(value: float, low: float, high: float, *, higher_is_better: bool = False) -> float:
    """把同一住宿段里的一个指标压到 0～1；没有跨度时该指标不区分候选。"""
    if high <= low:
        return 0.0
    value = min(high, max(low, value))
    return (high - value) / (high - low) if higher_is_better else (value - low) / (high - low)


def _tier_sorted(options: list[Any], price_level: str) -> list[Any]:
    """按档位对单个住宿段归一化排序；0 星是未知值，不当作最低星级参与计算。"""
    weights = _TIER_WEIGHTS.get(str(price_level or ""))
    if not weights:
        return sorted(options, key=lambda item: hotel_rank(item.pricePerNight, item.starRating))
    valid_prices = [float(item.pricePerNight) for item in options if float(item.pricePerNight) >= _MIN_HOTEL_PRICE]
    known_stars = [float(item.starRating) for item in options if float(item.starRating) > 0]
    if not valid_prices:
        return list(options)
    price_low, price_high = min(valid_prices), max(valid_prices)
    star_low = min(known_stars) if known_stars else 0.0
    star_high = max(known_stars) if known_stars else 0.0
    price_weight, star_weight = weights

    def key(item: Any) -> tuple:
        price, star = float(item.pricePerNight), float(item.starRating)
        if price < _MIN_HOTEL_PRICE:
            return (2, 1, float("inf"), price)
        unknown = star <= 0
        price_cost = _normalized_cost(price, price_low, price_high)
        # 未知星级不伪装成 0 星参与加权；候选排序时单独放在已知星级之后。
        star_cost = 0.0 if unknown else _normalized_cost(star, star_low, star_high, higher_is_better=True)
        total = price_weight * price_cost + star_weight * star_cost
        return (0, int(unknown), total, price)

    return sorted(options, key=key)


def pick_best_hotel(options: list[Any], price_level: str = "不限") -> Optional[Any]:  # 代码代选一家酒店
    """从门店里挑一家；全都是低得离谱的价格就返回 None（不硬挑，交给调用方老实说明）

    "低得离谱"的标准和 hotel_rank 用的是同一个数（_MIN_HOTEL_PRICE）
    """
    if not options:  # 没有候选
        return None  # 返回 None
    best = _tier_sorted(options, price_level)[0]  # 取当前档位排序最靠前的
    return None if float(best.pricePerNight) < _MIN_HOTEL_PRICE else best  # 最好的价格都不合理就不选


def _reid(segment_id: str, items: list[Any], field: str) -> list[Any]:  # 给候选重新编号，编号带段号，全程唯一
    """给候选重新编号，保证一段里唯一：h1-1、h1-2（门店）、b2-1（品牌）

    每段解析出来的编号都是 h1、h2、b1、b2，几段拼在一起就撞号了（第 2 段的 h1 和第 1 段的同名），
    所以改成 {segment_id}-{序号}，提交和核对都认这个编号
    """
    return [item.model_copy(update={field: f"{segment_id}-{index}"})  # 复制一份，只改编号
            for index, item in enumerate(items, 1)]  # 从 1 开始数


def _filter_and_sort(options: list[Any], segment: HotelSegmentInput) -> list[Any]:
    """执行 MCP 未必支持的硬筛选，并按本轮相对偏好排序。"""
    excluded = {name.strip() for name in segment.excludedHotels if name.strip()}
    filtered = [option for option in options if (
        (segment.priceMin is None or float(option.pricePerNight) >= float(segment.priceMin))
        and (segment.priceMax is None or float(option.pricePerNight) <= float(segment.priceMax))
        and (segment.starMin is None or float(option.starRating) >= float(segment.starMin))
        and (segment.starMax is None or float(option.starRating) <= float(segment.starMax))
        and option.hotelName.strip() not in excluded
    )]
    if segment.sortPreference == "cheaper":
        return sorted(filtered, key=lambda item: (
            float(item.pricePerNight), float(item.starRating) <= 0, -float(item.starRating),
        ))
    if segment.sortPreference == "better":
        return sorted(filtered, key=lambda item: (
            float(item.starRating) <= 0, -float(item.starRating), float(item.pricePerNight),
        ))
    return _tier_sorted(filtered, segment.priceLevel)


def _next_page_token(raw: Any) -> str:
    """从 searchHotels 原始响应中取分页游标；格式不符时视为没有下一页。"""
    try:
        value = json.loads(mcp_text(raw)).get("nextPageToken")
        return str(value or "").strip()
    except (TypeError, ValueError, json.JSONDecodeError):
        return ""


def _deduplicate_hotels(options: list[Any]) -> list[Any]:
    """分页结果按门店、地址和每晚价去重，保留第一次出现的记录。"""
    seen: set[tuple[str, str, float]] = set()
    out: list[Any] = []
    for item in options:
        key = (item.hotelName.strip(), item.address.strip(), float(item.pricePerNight))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


async def _wide_price_fallback(
    tool: BaseTool, segment: HotelSegmentInput, nights: int, limit: int,
) -> list[Any]:
    """最高价查询空结果时宽查最多三页，再由本地硬条件严筛；不会放宽用户条件。"""
    args = build_args(
        tool, segment.city, segment.checkInDate, nights, segment.guestCount,
        segment.priceLevel, limit, price_min=None, price_max=None,
        star_min=segment.starMin, star_max=segment.starMax,
        required_tags=segment.requiredTags, criteria_label="",
    )
    collected: list[Any] = []
    token = ""
    for page in range(1, _MAX_FALLBACK_PAGES + 1):
        page_args = dict(args)
        if token:
            page_args["nextPageToken"] = token
        raw = await tool.ainvoke(page_args)
        parsed = hotels_from_raw(raw, nights, 100)
        collected = _deduplicate_hotels(collected + parsed)
        filtered = _filter_and_sort(collected, segment)
        token = _next_page_token(raw)
        app_logger.info(
            f"🏨 酒店宽查严筛：{segment.city} 第{page}页，"
            f"本页解析={len(parsed)}，累计={len(collected)}，过滤后={len(filtered)}，下一页={bool(token)}"
        )
        # 有分页时至少查到第 2 页；已有足够候选或没有下一页就停止，最多查 3 页。
        if not token or (page >= 2 and len(filtered) >= min(limit, _FALLBACK_ENOUGH)):
            return filtered[:limit]
    return _filter_and_sort(collected, segment)[:limit]


async def _query_one_segment(  # 查一站，失败就降级成品牌候选
    tool: Optional[BaseTool], segment_id: str, segment: HotelSegmentInput, limit: int  # 查询工具、段号、这站的参数、数量上限
) -> HotelMultiSegmentItem:  # 返回这一站的卡片数据
    """查一段的住宿（由 asyncio.gather 几段一起调）

    出错了、或者解析不出门店，都只影响这一段：这一段改成给品牌，其他段照常返回
    """
    nights = stay_nights(segment.checkInDate, segment.checkOutDate)  # 算住几晚
    options: list[Any] = []  # 候选，默认没有
    query_status = "unavailable" if tool is None else "no_match"
    query_message = "酒店数据源当前不可用" if tool is None else ""
    if tool is not None:  # 有工具才查
        args = build_args(  # 拼查询参数
            tool, segment.city, segment.checkInDate, nights,  # 城市、入住日期、晚数
            segment.guestCount, segment.priceLevel, limit,  # 人数、档位、数量上限
            price_min=segment.priceMin, price_max=segment.priceMax,
            star_min=segment.starMin, star_max=segment.starMax,
            required_tags=segment.requiredTags, criteria_label=segment.criteriaLabel,
        )  # 参数写完了
        try:  # 可能失败
            raw = await tool.ainvoke(args)  # 调酒店工具
            parsed = hotels_from_raw(raw, nights, limit)
            options = _filter_and_sort(parsed, segment)[:limit]
            app_logger.info(
                f"🏨 酒店查询：{segment.city} 价上限={segment.priceMax}，"
                f"解析={len(parsed)}，过滤后={len(options)}"
            )
            # 部分 MCP 价格过滤会漏掉后续页低价门店。只在带最高价且结果为空时宽查，
            # 最终仍由 _filter_and_sort 执行用户价格硬条件，不会展示超预算候选。
            if not options and segment.priceMax is not None:
                options = await _wide_price_fallback(tool, segment, nights, limit)
            query_status = "ok" if options else "no_match"
            if not options:
                query_message = f"没有找到满足“{segment.criteriaLabel or segment.priceLevel}”的住宿"
        except Exception as exc:                  # 这一段的服务抖了、超时了、额度用完了：只有这一段改成给品牌，别的段照常
            # 记一条，这一站走品牌候选
            app_logger.warning(f"⚠️ hotel_multi_segment {segment_id}（{segment.city}）查询失败，本段降级品牌模式：{exc}")
            query_status = "query_failed"
            query_message = "酒店数据源查询失败，请稍后重试"
    base = {  # 几种形态共用的字段
        "segment_id": segment_id, "city": segment.city, "checkInDate": segment.checkInDate,  # 段号、城市、入住日期
        "checkOutDate": segment.checkOutDate, "guestCount": segment.guestCount,  # 退房日期和人数
        "priceLevel": segment.priceLevel,  # 档位
        "criteriaLabel": segment.criteriaLabel,
        "queryStatus": query_status,
        "queryMessage": query_message,
    }  # 字典写完了
    if options:                                   # 情况 A：查到了真实门店 → mode="hotel"
        return HotelMultiSegmentItem(  # 有门店候选
            # 门店模式，品牌列表是空的
            **base, mode="hotel", hotel_list=_reid(segment_id, options, "hotel_id"), brand_list=[],
        )  # 返回写完了
    # 有明确硬条件时，查不到匹配项就返回空段；不能拿未验证价格/星级/标签的品牌冒充满足条件。
    strict = any((segment.priceMin is not None, segment.priceMax is not None, segment.starMin is not None,
                  segment.starMax is not None, segment.excludedHotels, segment.requiredTags))
    if strict:
        return HotelMultiSegmentItem(**base, mode="hotel", hotel_list=[], brand_list=[])
    # 情况 B：默认查询拿不到报价 → mode="brand"（按档位给常见连锁品牌，不编门店和价格）
    return HotelMultiSegmentItem(
        **base, mode="brand", hotel_list=[],  # 品牌模式，门店列表是空的
        brand_list=_reid(segment_id, brand_fallback(segment.priceLevel), "brand_id"),  # 给品牌候选，不猜价格
    )  # 返回写完了


async def build_hotel_multi_segment_payload(  # 查全部住宿段，拼成一张卡片
    segments: list[Any],  # 各站的参数
    max_options_per_segment: int = 10,  # 每站最多几家
    cache_key: Optional[str] = None,  # 缓存键，用会话 id
) -> HotelMultiSegmentPayload:  # 返回卡片数据
    """同时查全部住宿段，拼成卡片要的数据，并存一份给提交时核对（不是工具，代码直接调）

    传进来几段就查几段；每段单独决定是门店还是品牌，可以混着来。
    cache_key 一般传会话 id，保证提交时核对的是这个会话自己的候选
    """
    try:  # 入参可能不合法
        # 统一成 HotelSegmentInput
        parsed = [seg if isinstance(seg, HotelSegmentInput) else HotelSegmentInput.model_validate(seg)
                  for seg in segments]  # 每一站
    except Exception as exc:  # 不合法
        app_logger.warning(f"⚠️ hotel_multi_segment 入参不合法，已降级为空 payload：{exc}")  # 记一条
        return HotelMultiSegmentPayload(segments=[])  # 返回空卡片
    if not parsed:  # 没有站
        return HotelMultiSegmentPayload(segments=[])  # 返回空卡片
    tool = await resolve_hotel_tool()             # 工具不在时每一段都会自动给品牌
    items = await asyncio.gather(*[                # 几段同时查，不是一段一段查
        _query_one_segment(tool, f"h{index}", segment, max_options_per_segment)  # 每站建一个查询
        for index, segment in enumerate(parsed, 1)  # 段号从 h1 开始
    ])  # 等全部查完
    payload = HotelMultiSegmentPayload(segments=list(items))  # 拼成整张卡片
    _PAYLOAD_CACHE.store(payload, cache_key)   # 存一份，提交时核对"选的这家存不存在"
    app_logger.info(  # 记一条
        f"🏨 hotel_multi_segment 出参：{len(payload.segments)} 段 / "  # 几站
        f"模式 {'、'.join(f'{s.segment_id}={s.mode}' for s in payload.segments)}"  # 每站是门店还是品牌
    )  # 日志写完了
    return payload  # 交回卡片


# ==================== 提交：只检查选的是不是候选里的（不检查日期） ====================
def _selection_text(segment: HotelMultiSegmentItem, item: HotelSubmitSelection) -> str:  # 定义函数 _selection_text：收 segment、item，返回 str
    """选中的那家写成一行给人看的文字（接口那边用它接着跑下一步）"""
    head = f"{segment.city}（{segment.checkInDate} 至 {segment.checkOutDate}）"  # 开头：城市和入住退房日期
    if item.mode == "hotel":  # 门店模式
        picked = next((h for h in segment.hotel_list if h.hotel_id == item.hotel_id), None)  # 找到选的那家
        if picked:  # 找到了
            # 写酒店、每晚价格、总价
            return f"{head}：{picked.hotelName}，{picked.pricePerNight:g}元/晚，总价 {picked.totalPrice:g}元"
    picked = next((b for b in segment.brand_list if b.brand_id == item.brand_id), None)  # 品牌模式，找到选的那个品牌
    if picked:  # 找到了
        # 写品牌，说明实时报价不可用
        return f"{head}：{picked.brandName}（实时报价不可用，仅选定品牌，具体门店到店择优选同档位）"
    return head  # 都没找到就只写开头


def _selection_price(segment: HotelMultiSegmentItem, item: HotelSubmitSelection) -> float:  # 取这一站选中的每晚价格，算预算要用
    """选中的那家每晚多少钱；品牌那种没有实时报价，返回 0 表示不算进预算

    和 _selection_text 读的是同一条候选，一个给人看，一个给代码算。
    与其让后面的代码从"358元/晚"这串字里抠出 358，不如在这里直接把数字给出去
    """
    if item.mode != "hotel":  # 品牌模式没有价格
        return 0.0  # 返回 0
    picked = next((h for h in segment.hotel_list if h.hotel_id == item.hotel_id), None)  # 找到选的那家
    return float(picked.pricePerNight) if picked else 0.0  # 取每晚价格，找不到返回 0


def validate_hotel_multi_submission(  # 提交时核对：门店和品牌两种都要查
    payload: HotelMultiSegmentSubmitPayload, cache_key: Optional[str] = None  # 用户提交的内容和缓存键
) -> HotelMultiSegmentSubmitResult:  # 返回核对结果
    """核对提交：段在不在、模式和发出去的一不一样、编号是不是这一段的候选、每段都选了没有"""
    cached = get_cached_payload(cache_key)  # 取当时推给用户的卡片
    if cached is None:                            # 还没查过就来提交：拦下，免得记下一家不存在的酒店
        return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
            ok=False, code="NO_PAYLOAD",  # 参数：ok、code
            msg="后端尚无住宿候选记录，请先获取住宿卡片后再提交",  # 提示语
        )  # 导入写完了
    items = payload.segments  # 用户选的内容
    if not items:  # 什么都没选
        return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
            ok=False, code="EMPTY_SELECTION", msg="提交内容为空，每段住宿都需要选择",  # 参数：ok、code、msg
        )  # 导入写完了
    by_id = {seg.segment_id: seg for seg in cached.segments}  # 按段号建索引
    unknown = [item.segment_id for item in items if item.segment_id not in by_id]  # 找不存在的段号
    if unknown:  # 有不存在的
        return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
            ok=False, code="SEGMENT_NOT_FOUND",  # 参数：ok、code
            msg=f"不存在的住宿段：{'、'.join(unknown)}；合法段为 {'、'.join(by_id)}",  # 提示语
        )  # 导入写完了
    for item in items:                            # 每一段都核对：提交的模式和候选编号要对得上
        segment = by_id[item.segment_id]  # 取这一站的卡片数据
        if item.candidate_version != segment.candidate_version:
            return HotelMultiSegmentSubmitResult(
                ok=False, code="STALE_CANDIDATE",
                msg=f"{item.segment_id} 段候选已更新，请使用最新住宿卡片重新选择",
            )
        # 提交的模式（门店 / 品牌）要和发给前端的一样
        if item.mode != segment.mode:
            return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
                ok=False, code="MODE_MISMATCH",  # 参数：ok、code
                # 卡片是门店模式，提交的却是品牌，或者反过来
                msg=f"{item.segment_id} 段下发模式为 {segment.mode}，提交的却是 {item.mode}，请重新选择",
            )  # 导入写完了
        if item.mode == "hotel":  # 门店模式
            if not item.hotel_id.strip():  # 没选酒店
                return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
                    ok=False,  # 成没成功：False
                    code="MISSING_HOTEL_ID" if item.brand_id.strip() else "EMPTY_SELECTION",  # 按情况给不同的结果码
                    msg=f"{item.segment_id} 段尚未选择酒店门店，请在卡片中选中一家后提交",  # 提示语
                )  # 导入写完了
            ids = {h.hotel_id for h in segment.hotel_list}  # 这一站的合法编号
            if item.hotel_id not in ids:  # 选的不在候选里
                return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
                    ok=False, code="HOTEL_NOT_FOUND",  # 参数：ok、code
                    msg=f"{item.segment_id} 段的酒店 {item.hotel_id} 不在候选列表中"  # 提示语
                        f"（合法候选：{'、'.join(sorted(ids)) or '无'}）",  # 提示语接上一行
                )  # 导入写完了
        else:  # 品牌模式
            if not item.brand_id.strip():  # 没选品牌
                return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
                    ok=False,  # 成没成功：False
                    code="MISSING_BRAND_ID" if item.hotel_id.strip() else "EMPTY_SELECTION",  # 按情况给不同的结果码
                    # 提示语
                    msg=f"{item.segment_id} 段尚未选择酒店品牌，请在卡片中选中一个品牌后提交",
                )  # 导入写完了
            ids = {b.brand_id for b in segment.brand_list}  # 这一站的合法编号
            if item.brand_id not in ids:  # 选的不在候选里
                return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
                    ok=False, code="BRAND_NOT_FOUND",  # 参数：ok、code
                    msg=f"{item.segment_id} 段的品牌 {item.brand_id} 不在候选列表中"  # 提示语
                        f"（合法候选：{'、'.join(sorted(ids)) or '无'}）",  # 提示语接上一行
                )  # 导入写完了
    chosen = {item.segment_id for item in items}  # 用户选了哪些站
    missing = [seg.segment_id for seg in cached.segments if seg.segment_id not in chosen]  # 住宿每站都必须选
    if missing:  # 有漏选
        return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
            ok=False, code="INCOMPLETE", msg=f"以下住宿段尚未选择：{'、'.join(missing)}",  # 参数：ok、code、msg
        )  # 导入写完了
    by_item = {item.segment_id: item for item in items}  # 按段号建索引
    # 走一遍就同时得到两样：给人看的文字，和每晚房价
    picked = {seg.city: _selection_price(seg, by_item[seg.segment_id]) for seg in cached.segments}
    return HotelMultiSegmentSubmitResult(  # 建 HotelMultiSegmentSubmitResult 对象返回
        ok=True, code="OK",  # 参数：ok、code
        msg=f"已收到 {len(items)} 段住宿选择，基础合法性校验通过（未做任何日期校验）",  # 提示语
        accepted=items,  # 确认下来的内容
        texts=[_selection_text(seg, by_item[seg.segment_id]) for seg in cached.segments],  # 每站的文字，按站的顺序
        prices={city: price for city, price in picked.items() if price > 0},  # 只留有价格的城市
    )  # 返回写完了


__all__ = [  # 对外公开的名字
    "HOTEL_MULTI_SEGMENT_SKILL",  # 卡片名字
    "build_hotel_multi_segment_payload",  # 查全部住宿段
    "get_cached_payload",  # 取缓存的卡片
    "hotel_rank",  # 排序
    "pick_best_hotel",  # 代选
    "validate_hotel_multi_submission",  # 提交时核对
]  # 列表写完了
