"""多段住宿卡片：住宿步由这里接上状态机

和多段高铁一个思路：每座城的酒店由代码一次性同时查完，前端用一张卡片让用户每座城选一家，一次提交：

  1. emit_hotel_skill_ui   手动模式：同时查每座城，把卡片推给前端
  2. auto_select_hotels    自动模式：不弹卡片，代码每座城选一家，然后进入行程生成
  3. apply_hotel_selection 前端提交卡片：检查一下提交的内容，记下选了哪家，进入行程生成（不检查日期）

每座城哪天入住、哪天退房，和交通那边用的是同一套算法（trip_schedule），所以酒店日期和车票日期对得上
"""
import json
from typing import Any, Optional  # 类型提示

from app.capabilities.base import SignatureCache, get_agent_and_state  # 公共基座：缓存、取状态
from app.capabilities.base.transport import cached_payload, push_card  # 查缓存和发卡片
from app.capabilities.hotel_multi_segment.hotel_agent_tool import (  # 查询和核对
    build_hotel_multi_segment_payload,  # 查全部住宿段
    _PAYLOAD_CACHE,  # 提交核对用的缓存
    pick_best_hotel,  # 代选一家酒店
    validate_hotel_multi_submission,  # 提交时核对
)  # 导入写完了
from app.capabilities.hotel_multi_segment.hotel_skill_schema import (  # 卡片的几个结构
    HOTEL_MULTI_SEGMENT_SKILL,  # 卡片名字
    HotelMultiSegmentPayload,  # 整张卡片
    HotelMultiSegmentSubmitPayload,  # 提交的内容
    HotelMultiSegmentSubmitResult,  # 提交的结果
    HotelSegmentInput,  # 一站的查询参数
)  # 导入写完了
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 住宿步之后的几步。提交时已经在这些步骤里，说明之前提交过了，直接当成功返回，不再改状态
_AFTER_STAY = {
    "food_planning", "itinerary_generation", "budget_summarization",  # 住宿之后的几步
}  # 集合写完了

# 表单的住宿档位（英文） → 查酒店时用的中文档位（hotel_parser 按中文关键字认档位）
_LEVEL_LABELS = {
    "any_hotel": "不限", "economy_hotel": "经济型",  # 空表单值在查询层解释为真正不限
    "comfort_hotel": "舒适型", "star_hotel": "高端豪华",  # 舒适与高端分开查询
    "hostel": "民宿", "youth_hostel": "青年旅社",  # 民宿和青旅
}  # 字典写完了


def _stay_cities(state: dict) -> list[str]:  # 要住的城市，顺序和交通同一个算法
    """要住宿的城市，按顺序。出发城市只有也写在目的地里时才算

    例子：北京→上海 = [上海]；北京→天津、上海 = [天津, 上海]；北京→北京 = [北京]
    """
    from app.core.trip_schedule import ordered_play_cities  # 放函数里 import
    req = state.get("user_requirement") or {}  # 取需求
    dest = str(state.get("selected_destination") or "")  # 优先用选定的目的地
    if not dest:  # 没选
        dest = str(req.get("destination") or "")  # 用需求里的
    return ordered_play_cities(str(req.get("departure_city") or ""), dest)  # 算城市顺序


def _stay_windows(state: dict) -> list[tuple[str, str, str]]:  # 算每站哪天入住、哪天退房
    """每座城的 (城市, 入住日, 离店日)

    用户填写了每站天数就按用户分配，否则平均分给每座城；出发当天入住。日期全由代码算，模型不参与。
    离店那天就是坐车去下一座城的那天；最后一座城在返程当天退房，所以 N 天一共住 N-1 晚（和预算一致）。
    最后一座城要是当天到当天走，就不订酒店。没有天数或者出发日期不对，返回空列表
    """
    from datetime import date as _date, timedelta as _timedelta  # 起别名，防止和变量撞名
    from app.core.trip_schedule import city_stay_days  # 用户分配优先，没填时仍按现有规则平均分配
    cities = _stay_cities(state)  # 要住的城市
    req = state.get("user_requirement") or {}  # 取需求
    dest = str(state.get("selected_destination") or "") or str(req.get("destination") or "")
    days = int(req.get("travel_days") or 0)  # 取天数
    try:  # 出发日期可能写错
        start = _date.fromisoformat(str(req.get("departure_date") or "")[:10])  # 解析成日期
    except Exception:  # 写错了
        return []  # 算不出
    if not cities or days <= 0:  # 没城市或没天数
        return []  # 算不出
    # 和车票日期同一套分法
    nights = city_stay_days(
        str(req.get("departure_city") or ""), dest, days, req.get("city_stays")
    )
    if not nights:  # 住不了
        return []  # 算不出
    out: list[tuple[str, str, str]] = []  # 结果放这
    offset = 0  # 从第几晚开始算
    # 最晚在返程当天退房，N 天住 N-1 晚
    last_out = max(days - 1, 1)
    for city, night in zip(cities, nights):  # 每座城配上住几晚
        cin, cout = offset, min(offset + night, last_out)  # 入住和退房是第几天，退房不能超过最后一天
        if cout > cin:  # 当天到、当天走：不用订酒店
            out.append((  # 这一站要住
                city,  # 记下这一站
                (start + _timedelta(days=cin)).isoformat(),  # 城市
                (start + _timedelta(days=cout)).isoformat(),  # 入住日期
            ))  # 退房日期
        offset += night  # 往后推这一站的晚数
    return out  # 交回每站的日期


def _segments(state: dict) -> list[HotelSegmentInput]:  # 拼每站的查询参数
    """拼查酒店参数；城市覆盖条件 > 本轮全局覆盖 > 原表单。"""
    req = state.get("user_requirement") or {}  # 取需求
    guest = max(1, int(req.get("adult_count") or 1) + int(req.get("children_count") or 0))  # 总人数，至少 1 人
    base_type = str((list(req.get("accommodation_types") or []) or ["any_hotel"])[0])
    prefs = state.get("accommodation_search_preferences") or {}
    # 兼容修复前已经写进 checkpoint 的错误条件（例如车次 06:37-07:14 被解析成 7～37 元）。
    # 新版只有经过明确用户重选解析的覆盖条件才带 source；旧的无来源覆盖不再参与酒店查询。
    if prefs and prefs.get("source") != "explicit_user_replan":
        prefs = {}
    default = dict(prefs.get("default") or {})
    city_prefs = prefs.get("cities") or {}
    out: list[HotelSegmentInput] = []
    for city, check_in, check_out in _stay_windows(state):
        criteria = {**default, **dict(city_prefs.get(city) or {})}
        kind = str(criteria.get("type") or base_type)
        level = _LEVEL_LABELS.get(kind, "不限")
        direction = str(criteria.get("direction") or "default")
        if direction not in {"cheaper", "better"}:
            direction = "default"
        labels = [level]
        if criteria.get("price_min") is not None:
            labels.append(f"≥{float(criteria['price_min']):g} 元/晚")
        if criteria.get("price_max") is not None:
            labels.append(f"≤{float(criteria['price_max']):g} 元/晚")
        if criteria.get("star_min") is not None:
            labels.append(f"{float(criteria['star_min']):g} 星及以上")
        if criteria.get("star_max") is not None:
            labels.append(f"≤{float(criteria['star_max']):g} 星")
        tags = [str(v) for v in criteria.get("required_tags") or [] if str(v).strip()]
        labels.extend(tags)
        if direction == "cheaper":
            labels.append("比原方案便宜")
        elif direction == "better":
            labels.append("品质升级")
        out.append(HotelSegmentInput(
            city=city, checkInDate=check_in, checkOutDate=check_out,
            guestCount=guest, priceLevel=level,
            priceMin=criteria.get("price_min"), priceMax=criteria.get("price_max"),
            starMin=criteria.get("star_min"), starMax=criteria.get("star_max"),
            sortPreference=direction,
            excludedHotels=[str(v) for v in criteria.get("excluded_names") or []],
            requiredTags=tags,
            criteriaLabel="｜".join(labels),
        ))
    return out


def _accom_types(state: dict) -> list[str]:  # 取表单勾的住宿类型
    """表单里勾的住宿档位（没勾就返回空列表）"""
    valid = {"any_hotel", "star_hotel", "comfort_hotel", "economy_hotel", "hostel", "youth_hostel"}
    # 表单勾的
    values = [t for t in ((state.get("user_requirement") or {}).get("accommodation_types") or []) if t in valid]
    prefs = state.get("accommodation_search_preferences") or {}
    if prefs and prefs.get("source") != "explicit_user_replan":
        prefs = {}
    overrides = [str((prefs.get("default") or {}).get("type") or "")]
    overrides.extend(str((v or {}).get("type") or "") for v in (prefs.get("cities") or {}).values())
    selected = list(dict.fromkeys([v for v in values + overrides if v in valid]))
    return selected or ["any_hotel"]  # 表单空数组表示不限，不再错误兜底成经济型


def hotel_card_mode(state: dict) -> bool:  # 要不要发住宿卡片
    """能不能发住宿卡片：有城市、出发日期和天数都正常就能发

    record_requirement_tool 和 select_destination_tool 已经把这几样都检查过了，所以正常走到住宿步一定是 True
    """
    return bool(_stay_windows(state))  # 有要住的站才发


# 同一个会话、同一批住宿，后面几轮直接用查过的结果，不再重复查
_SIG_CACHE: SignatureCache[HotelMultiSegmentPayload] = SignatureCache("hotel")


def _any_has_candidates(payload: HotelMultiSegmentPayload) -> bool:  # 判断有没有内容可展示
    """有没有可以给用户选的：只要有一座城有门店或品牌就算有

    以前把它改成"每座城都有真实门店"，结果下发卡片也受影响：一座城降级成品牌、
    另一座城查到了门店，整张卡片都不发，用户看到"各站都查不到"。后来改回原样
    """
    return any(seg.hotel_list or seg.brand_list for seg in payload.segments)  # 有一座城有门店或品牌就算有


def _cacheable_payload(payload: HotelMultiSegmentPayload) -> bool:
    """数据源故障时品牌兜底可以展示，但不能缓存，下一轮仍要重新查询实时报价。"""
    return _any_has_candidates(payload) and not any(
        seg.queryStatus in {"query_failed", "unavailable"} for seg in payload.segments
    )


def _hotel_signature(segments: list[HotelSegmentInput]) -> str:  # 把每站的日期拼成缓存键
    """全部影响候选的字段都进入签名，条件变化绝不能复用旧卡片。"""
    return json.dumps(
        [segment.model_dump(mode="json", exclude_none=False) for segment in segments],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _preserved_selection_ids(state: dict, payload: HotelMultiSegmentPayload) -> dict[str, str]:
    """分城重查时，把未修改城市原先选中的门店在新卡片中预选回来。"""
    prefs = state.get("accommodation_search_preferences") or {}
    affected = set((prefs.get("affected_cities") or [])) if prefs.get("source") == "explicit_user_replan" else set()
    if not affected:
        return {}
    old_lines = [str(v) for v in ((state.get("replan_backup") or {}).get("selected_hotels") or [])]
    selected: dict[str, str] = {}
    for segment in payload.segments:
        if segment.city in affected:
            continue
        line = next((item for item in old_lines if item.startswith(segment.city)), "")
        if not line:
            continue
        hotel = next((item for item in segment.hotel_list if item.hotelName in line), None)
        brand = next((item for item in segment.brand_list if item.brandName in line), None)
        if hotel:
            selected[segment.segment_id] = hotel.hotel_id
        elif brand:
            selected[segment.segment_id] = brand.brand_id
    return selected


async def _payload_for(  # 查数据，优先用缓存
    conversation_id: str, segments: list[HotelSegmentInput], state: Optional[dict] = None
) -> HotelMultiSegmentPayload:  # 返回卡片
    """同一会话同一批住宿只查一次；每座城都没查到就不缓存，下一轮再查"""
    previous = _PAYLOAD_CACHE.get(conversation_id)

    async def _build_versioned() -> HotelMultiSegmentPayload:
        prefs = (state or {}).get("accommodation_search_preferences") or {}
        affected = set((prefs.get("affected_cities") or [])) \
            if prefs.get("source") == "explicit_user_replan" else set()
        old_by_city = {item.city: item for item in (previous.segments if previous else [])}
        # 分站修改只查目标城市；未修改城市复用上一版候选和版本。
        query_segments = [item for item in segments if not affected or item.city in affected]
        queried = await build_hotel_multi_segment_payload(query_segments, cache_key=None)
        fresh_by_city = {item.city: item for item in queried.segments}
        merged = []
        for index, item in enumerate(segments, 1):
            old = old_by_city.get(item.city)
            if affected and item.city not in affected and old is not None:
                merged.append(old)
                continue
            fresh = fresh_by_city.get(item.city)
            if fresh is not None:
                segment_id = f"h{index}"
                hotels = [hotel.model_copy(update={"hotel_id": f"{segment_id}-{n}"})
                          for n, hotel in enumerate(fresh.hotel_list, 1)]
                brands = [brand.model_copy(update={"brand_id": f"{segment_id}-{n}"})
                          for n, brand in enumerate(fresh.brand_list, 1)]
                merged.append(fresh.model_copy(update={
                    "segment_id": segment_id,
                    "hotel_list": hotels,
                    "brand_list": brands,
                    "candidate_version": (old.candidate_version + 1) if old else 1,
                }))
        payload = HotelMultiSegmentPayload(segments=merged)
        _PAYLOAD_CACHE.store(payload, conversation_id)
        return payload

    return await cached_payload(  # 走公共的缓存流程
        _SIG_CACHE, _PAYLOAD_CACHE, conversation_id, _hotel_signature(segments),  # 两个缓存、会话 id、签名
        # 没命中就真的去查
        _build_versioned, _cacheable_payload,
    )  # 调用写完了


async def emit_hotel_skill_ui(  # 把住宿卡片推给前端
    stream: Any, conversation_id: str, state: dict  # 事件流、会话 id、当前状态
) -> tuple[Optional[HotelMultiSegmentPayload], str]:  # 返回卡片和状态
    """手动模式：同时查每座城，把卡片推给前端

    返回 (payload, status)，调用方按 status 决定回复写什么：
      pushed    已经推了卡片
      empty     每座城都没查到，没推卡片（要老实告诉用户）
      skipped   没有城市或者日期不对，没法查
    """
    segments = _segments(state)  # 拼各站参数
    if not segments:  # 没有要住的站
        return None, "skipped"  # 跳过
    payload = await _payload_for(conversation_id, segments, state)  # 查数据，优先用缓存
    if not _any_has_candidates(payload):  # 全部都没候选
        app_logger.warning("⚠️ 住宿步各站候选全为空，本次不下发选择卡片")  # 记一条
        return payload, "empty"  # 交回原因，执行器据此给出“无匹配/查询失败”的准确说明
    push_card(stream, HOTEL_MULTI_SEGMENT_SKILL, payload,  # 推卡片
              f"🏨 已下发多段住宿选择卡片：{len(payload.segments)} 站"  # 日志文字
              f"（模式 {[f'{s.segment_id}={s.mode}' for s in payload.segments]}）",
              initial_selections=_preserved_selection_ids(state, payload))  # 每站是门店还是品牌
    return payload, "pushed"  # 告诉执行器推出去了


def build_lead_text(payload: Optional[HotelMultiSegmentPayload]) -> str:  # 卡片上面那句话
    """卡片上面那段提示：把每一站的城市和入住、离店日期都写出来，免得用户分不清哪家酒店在哪座城"""
    if not payload or not payload.segments:  # 没有卡片
        return ""  # 不写
    lines = []  # 每站一行
    for index, seg in enumerate(payload.segments, 1):  # 每一站
        note = "门店候选" if seg.mode == "hotel" else "品牌候选，该城市实时报价暂不可用"  # 门店候选还是品牌候选
        if seg.criteriaLabel:
            note = f"{note}；条件：{seg.criteriaLabel}"
        lines.append(  # 写一行
            # 第几站、哪天入住离店
            f"- 第 {index} 站 {seg.city}：{seg.checkInDate} 入住 · {seg.checkOutDate} 离店（{note}）"
        )  # 这一行写完了
    return (  # 拼成完整文字
        f"已为您**并行查询**全部 {len(payload.segments)} 站的住宿候选：\n"  # 说明查了几站
        + "\n".join(lines)  # 每站一行
        + "\n请在下方卡片中**按城市逐站**选择（每站卡片顶部都标注了所在城市与入住日期），"  # 请用户逐站选择
          "全部选完后在预览页一次性提交。\n"  # 提示语接上一行
    )  # 返回写完了


def build_empty_text(payload: Optional[HotelMultiSegmentPayload]) -> str:
    """全部为空时区分无匹配与数据源失败，并保留恢复入口。"""
    segments = list(payload.segments) if payload else []
    if segments and all(item.queryStatus == "no_match" for item in segments):
        details = "；".join(f"{item.city}：{item.queryMessage}" for item in segments)
        return f"⚠️ 新条件下没有匹配的住宿（{details}）。您可以放宽条件，或回复「恢复原方案」。"
    return "⚠️ 住宿数据源本次查询失败，原方案备份仍保留。您可以稍后重试，或回复「恢复原方案」。"


def latest_hotel_payload(conversation_id: str) -> Optional[HotelMultiSegmentPayload]:
    return _PAYLOAD_CACHE.get(conversation_id)


def _next_step(state: dict) -> tuple[dict, str]:  # 住宿之后该去哪一步：餐饮和行程
    """住宿选完以后去哪一步：直接去行程生成，不再单独问餐饮

    餐饮偏好表单上必填，住宿是最后一项要用户自己选的，选完就该出行程了（手动、自动都一样）。
    表单里万一没有餐饮偏好，就按"特色美食"记，不能为了一个空值把用户卡在餐饮那一步
    """
    # 表单填过的饮食偏好
    prefs = [str(v) for v in ((state.get("user_requirement") or {}).get("food_preferences") or [])]
    return {"selected_food_types": prefs or ["specialty"]}, "itinerary_generation"  # 有就直接用，没有用默认值，直接进行程步


async def auto_select_hotels(conversation_id: str, state: dict) -> list[str]:  # 全程交给 AI 时由代码选好各站
    """自动模式：不弹卡片，代码每座城选一家，然后进入行程生成

    返回每座城选中的文字；返回空列表表示没选全、没往下走
    """
    segments = _segments(state)  # 拼各站参数
    if not segments:  # 没有要住的站
        return []  # 返回空列表
    payload = await _payload_for(conversation_id, segments, state)  # 查数据，优先用缓存
    texts: list[str] = []  # 每站的文字
    prices: dict[str, float] = {}  # 每座城的价格
    for seg in payload.segments:  # 每一站
        head = f"{seg.city}（{seg.checkInDate} 至 {seg.checkOutDate}）"  # 开头：城市和日期
        if seg.hotel_list:  # 有门店候选
            # 挑法和快速通道一样：按经济/舒适/高端的分档归一化权重排序；价格低得离谱的不要。
            # 全都低得离谱就不硬选，这一轮不往下走。
            hotel = pick_best_hotel(list(seg.hotel_list), seg.priceLevel)
            if hotel is None:  # 都不合适
                break  # 这一轮不推进
            texts.append(  # 写一行
                # 酒店、价格、总价
                f"{head}：{hotel.hotelName}，{hotel.pricePerNight:g}元/晚，总价 {hotel.totalPrice:g}元"
            )  # 这一行写完了
            if float(hotel.pricePerNight) > 0:     # 顺便记下房价，预算要用
                prices[seg.city] = float(hotel.pricePerNight)  # 记下价格，算预算要用
        elif seg.brand_list:  # 只有品牌候选
            texts.append(  # 写一行
                f"{head}：{seg.brand_list[0].brandName}（实时报价不可用，仅选定品牌，"  # 品牌，说明实时报价不可用
                f"具体门店到店择优选同档位）"  # 提示语接上一行
            )  # 这一行写完了
    if len(texts) != len(payload.segments):  # 有站没选上
        app_logger.warning(  # 记一条
            # 几站有候选
            f"⚠️ 住宿自动模式代选不完整（{len(texts)}/{len(payload.segments)} 站有候选），本轮不推进"
        )  # 日志写完了
        return []  # 这一轮不推进
    agent, config, _ = await get_agent_and_state(conversation_id)  # 取 Agent 和配置
    extra, step = _next_step(state)  # 算下一步
    upd: dict = {  # 要写进状态的内容
        "selected_hotels": texts, "current_step": step,  # 选好的酒店和下一步
        "stay_prices": prices,      # 预算工具直接读这份数字，不用从展示文字里抠价格
        # 档位一定要写：表单没勾表示不限，用内部值 any_hotel 满足后续步骤的必填检查
        "selected_accommodation_types": _accom_types(state),
        **extra,  # 餐饮类型也一起写
    }  # 字典写完了
    from app.services.state_writer import write_state  # 统一入口：Ambiguous update 有兜底
    await write_state(agent, config, upd)  # 写进状态
    app_logger.info(f"✅ 住宿自动模式已代选 {len(texts)} 站，推进到 {step}")  # 记一条
    return texts  # 返回每站的文字


async def apply_hotel_selection(  # 处理住宿卡片的提交
    conversation_id: str, payload: HotelMultiSegmentSubmitPayload  # 会话 id 和用户提交的内容
) -> HotelMultiSegmentSubmitResult:  # 返回提交结果
    """前端提交卡片：检查提交的内容，记下每座城选了哪家，进入行程生成（不检查日期）"""
    result = validate_hotel_multi_submission(payload, cache_key=conversation_id)  # 先核对提交的内容
    if not result.ok:  # 不合法
        return result  # 直接返回错误
    agent, config, state = await get_agent_and_state(conversation_id)  # 取 Agent 和状态
    # 只有还在住宿步才能提交。重复提交（前端连点、已经提交过）直接当成功返回，
    # 不能把已经往前走的状态机又拉回住宿步
    step = str(state.get("current_step") or "")
    if step != "accommodation_planning":  # 不在住宿步
        if step in _AFTER_STAY:  # 已经过了住宿步
            return HotelMultiSegmentSubmitResult(  # 多半是重复提交，不算错
                ok=True, code="OK", msg="该批住宿已确认，无需重复提交",  # 告诉前端已经确认过了
                accepted=list(payload.segments),  # 带回确认的内容
                texts=list(state.get("selected_hotels") or []),  # 带回已选的文字
                next_step=step,      # 提示语按现在实际所在的步骤写
            )  # 返回写完了
        return HotelMultiSegmentSubmitResult(  # 别的步骤不能提交
            ok=False, code="STEP_MISMATCH",  # 结果码
            msg=f"当前流程步骤为 {step or '未知'}，不在住宿确认阶段，无法提交住宿",  # 提示语
        )  # 返回写完了
    extra, nxt = _next_step(state)  # 算下一步
    upd: dict = {  # 要写进状态的内容
        "selected_hotels": result.texts,  # 选好的酒店
        "stay_prices": dict(result.prices),   # 检查提交时已经算好了，这里直接存
        "current_step": nxt,  # 下一步
        # 档位一定要写；没勾是已确认“不限”，不是经济型
        "selected_accommodation_types": _accom_types(state),
        **extra,  # 餐饮类型也一起写
    }  # 字典写完了
    from app.services.state_writer import write_state  # 统一入口：Ambiguous update 有兜底
    await write_state(agent, config, upd)  # 写进状态
    app_logger.info(f"🏨 多段住宿已提交并落库：{len(result.texts)} 站，推进到 {nxt}")  # 记一条
    return result.model_copy(update={  # 返回结果，只换一句提示语
        "msg": f"已确认 {len(result.texts)} 站住宿，继续为您安排餐饮与行程",  # 告诉用户接下来做什么
        "next_step": nxt,   # 接口按它挑接下来那句提示语（行程步 → "正在生成行程报告"）
    })  # 返回写完了


__all__ = [  # 对外公开的名字
    "hotel_card_mode",  # 要不要发卡片
    "emit_hotel_skill_ui",  # 推卡片
    "auto_select_hotels",  # 代选
    "apply_hotel_selection",  # 处理提交
    "build_lead_text",  # 卡片上面那句话
    "build_empty_text",
    "latest_hotel_payload",
]  # 列表写完了
