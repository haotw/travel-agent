"""多段高铁卡片：交通步选高铁时，由这里接上状态机

所有段由代码一次性同时查完，前端用一张卡片让用户把每段都选好，一次提交：

  1. emit_train_skill_ui    手动模式：同时查全部段，把卡片推给前端
  2. auto_select_train_legs 自动模式：不弹卡片，代码按"有票的里面，耗时 + 价格最好"代选，然后进入住宿步
  3. apply_train_selection  前端提交卡片：检查一下提交的内容，记下选了哪一班，进入住宿步

注意：全程不比较前一段的到站时间和后一段的发车时间，也不判断换乘时间够不够（用户明确这么要求的）
"""
from typing import Any, Awaitable, Callable, Optional  # 类型提示
import re

# 公共基座：缓存、取状态、算段号
from app.capabilities.base import SignatureCache, duration_to_minutes, get_agent_and_state, leg_signature, legs_with_dates
from app.capabilities.base.transport import (  # 固定流程的几个函数
    # 查缓存、记选择、发卡片、看步骤
    cached_payload, chosen_entries, commit_legs, fill_ledger, legs_for_mode, mode_requested, push_card, step_guard,
)  # 导入写完了
from app.capabilities.train_multi_segment.train_agent_tool import (  # 查询和核对
    build_train_multi_segment_payload,  # 查全部交通段
    build_train_segment,  # 只查一段（段级重查/修复单段）
    _PAYLOAD_CACHE,  # 提交核对用的缓存
    ticket_available,  # 判断买不买得到
    get_cached_payload,  # 读取提交侧校验缓存（查询侧由 build_train_multi_segment_payload 写入）
    train_score,  # 打分
    validate_train_submission,  # 提交时核对
    requery_train_segment as _requery_cached_segment,
)  # 导入写完了
from app.capabilities.train_multi_segment.train_skill_schema import (  # 卡片的几个结构
    TRAIN_MULTI_SEGMENT_SKILL,  # 卡片名字
    TrainLeg,  # 一段的查询参数
    TrainMultiSegmentPayload,  # 整张卡片
    TrainSubmitPayload,  # 提交的内容
    TrainSubmitResult,  # 提交的结果
    TrainRequeryRequest,
    TrainRequeryResult,
    TrainSearchCriteria,
)  # 导入写完了
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 每一轮都重新推一次卡片，不做"推过就不推"。用户刷新页面后卡片可能不见了，
# 要是推过就不再推，用户就再也提交不了，交通步卡死。重推不会重复查 12306（有 _SIG_CACHE 缓存），
# 前端同一种卡片只显示最新的一张，所以界面上看不出重复

# 表单里的交通方式可能是中文，也可能是模型转成的英文，两种都认
_TRAIN_WORDS = {"train", "高铁", "火车", "动车", "高铁/火车"}


def train_mode_requested(state: dict) -> bool:  # 这次是不是走高铁
    """这次交通是不是走高铁卡片

    表单勾了高铁、或者已经选定了高铁，就走高铁。
    一种认得的方式都没有时（没勾，或者勾的是"大巴"这种认不出来的）也按高铁走：
    交通步只有卡片这一条路，总得有一种卡片接手，不然没人去查真实班次
    """
    if mode_requested(state, "train", _TRAIN_WORDS):  # 勾了高铁或已选定高铁
        return True  # 就是
    # 航班、自驾的包反过来也要 import 这个文件，所以放在函数里 import，免得循环导入
    from app.capabilities.flight_multi_segment.flight_flow import flight_mode_requested
    from app.capabilities.driving_multi_segment.driving_flow import driving_mode_requested  # 放函数里 import，免得循环导入
    return not (flight_mode_requested(state) or driving_mode_requested(state))  # 航班和自驾都没选，也按高铁走


def multi_leg_train(state: dict) -> bool:  # 要不要发高铁卡片：走高铁而且至少有一段交通
    """要不要发高铁卡片：走高铁，而且至少有一段交通（0 段是本地游玩，执行器会直接跳过交通步）"""
    return train_mode_requested(state) and len(_legs_with_dates(state)) >= 1  # 两个条件都要满足


def _legs_with_dates(state: dict) -> list[TrainLeg]:  # 把交通段转成高铁的查询参数
    """只查属于高铁的段；leg_modes 为空时等于原来的全部段"""
    return [TrainLeg(from_=frm, to=to, travel_date=day) for frm, to, day in legs_for_mode(state, "train")]


def _fmt_option(opt: Any) -> str:  # 把一个候选写成一行文字
    """把一趟车写成一行文字，比如 "G1 09:00-13:28 二等座553元"，行程步直接拿来用"""
    price = f"{opt.price:g}"  # :g 去掉多余的小数点
    return f"{opt.trainNo} {opt.startTime}-{opt.endTime} {opt.seatType}{price}元"  # 车次、时刻、座位、票价

async def emit_train_skill_ui(  # 把高铁卡片推给前端
    stream: Any, conversation_id: str, state: dict  # 事件流、会话 id、当前状态
) -> tuple[Optional[TrainMultiSegmentPayload], str]:  # 返回卡片和状态
    """手动模式：同时查全部段，把卡片推给前端

    返回 (payload, status)，调用方按 status 决定回复写什么：
      pushed    已经推了卡片
      empty     每段都没查到车，没推卡片（要老实告诉用户）
      skipped   这次不走高铁卡片（没选高铁，或者 0 段）
    """
    if not train_mode_requested(state):  # 没走高铁
        return None, "skipped"  # 跳过
    legs = _legs_with_dates(state)  # 取交通段
    if len(legs) < 1:                        # 0 段（出发地就是目的地）不推空卡片
        return None, "skipped"  # 没有交通段，跳过
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    # 即使当前条件无结果也要下发卡片：用户可以在段内放宽时间或切换真实车站重查。
    push_card(stream, TRAIN_MULTI_SEGMENT_SKILL, payload,  # 推卡片
              f"🚄 已下发多段高铁选择卡片：{len(payload.segments)} 段"  # 日志文字
              f"（各段候选 {[len(s.train_list) for s in payload.segments]}）")  # 每段几个候选
    return payload, "pushed"  # 告诉执行器推出去了


def build_lead_text(payload: Optional[TrainMultiSegmentPayload]) -> str:  # 卡片上面那句话
    """卡片上面那句提示，固定的话，不让模型自己写"""
    n = len(payload.segments) if payload else 0  # 有几段
    # 告诉用户查到了
    return (f"已为您**并行查询**到全部 {n} 段高铁的真实班次（段与段同时查询，未做先后校验）。"
            f"请在下方卡片中依次选定每一段车次，确认无误后一次提交。\n")  # 请用户选好再提交


# 同一个会话、同一批段，后面几轮直接用查过的结果，不再重复查 12306。
# 90 秒 TTL：包括"某段没有班次"的结果也缓存一小会儿——以前这种不缓存，最慢的路线每次都要重查；
# 90 秒后自动过期重查，卡片上标了查询时间，用户能看出数据是什么时候的。
_SIG_CACHE: SignatureCache[TrainMultiSegmentPayload] = SignatureCache("train", ttl_seconds=90)


# 查数据，优先用缓存
async def _payload_for(conversation_id: str, legs: list[TrainLeg]) -> TrainMultiSegmentPayload:
    """同一会话同一批段只查一次 12306：缓存里有就直接用，没有就同时查全部段"""
    return await cached_payload(  # 走公共的缓存流程
        _SIG_CACHE, _PAYLOAD_CACHE, conversation_id, leg_signature(legs),  # 两个缓存、会话 id、路线签名
        # 没命中就真的去查；查到的都存（包括某段没班次），90 秒后自然过期
        lambda: build_train_multi_segment_payload(legs, cache_key=conversation_id), lambda _p: True,
    )  # 调用写完了


_INVALID_STATION_NAMES = {"type", "text", "id", "content", "role", "mimetype", "mime_type"}


def _has_real_station_options(payload: Optional[TrainMultiSegmentPayload]) -> bool:
    """旧卡片曾把 MCP 的 type/text/id 当站名；这种缓存必须作废并重新查。"""
    if not payload or not payload.segments:
        return False
    for segment in payload.segments:
        for options in (segment.from_station_options, segment.to_station_options):
            if not options:
                return False
            if any(not item.name.strip() or item.name.strip().lower() in _INVALID_STATION_NAMES
                   for item in options):
                return False
    return True


def _restore_train_payload(
    conversation_id: str, legs: list[TrainLeg], saved: TrainMultiSegmentPayload | None,
) -> TrainMultiSegmentPayload | None:
    expected = [(leg.from_, leg.to, leg.travel_date) for leg in legs]
    cached = get_cached_payload(conversation_id)
    if cached and [(seg.from_, seg.to, seg.date) for seg in cached.segments] == expected:
        return cached
    if saved and [(seg.from_, seg.to, seg.date) for seg in saved.segments] == expected:
        _PAYLOAD_CACHE.store(saved, conversation_id)
        _SIG_CACHE.store(conversation_id, leg_signature(legs), saved)
        return saved
    _PAYLOAD_CACHE.discard(conversation_id)
    return None


async def ensure_train_requery_payload(
    conversation_id: str, saved: TrainMultiSegmentPayload | None = None, *, state: dict | None = None,
    segment_id: str | None = None,
) -> Optional[TrainMultiSegmentPayload]:
    """为旧历史卡片恢复服务器候选缓存，并清除修复前的脏车站数据。

    卡片会随聊天消息持久化，但提交核对缓存只在进程内。后端重启后，用户展开旧卡片筛选区时
    缓存可能为空；修复前的进程缓存还可能带 type/text/id。

    segment_id 给了就只重查这一段（用户只改一段的站/席别）；只有完全恢复不了时才全量重查，
    避免"重启后点一个筛选条件 → 先把 3 段全部重查一遍"。
    """
    if state is None:
        _, _, state = await get_agent_and_state(conversation_id)
    if state.get("current_step") != "transport_planning":
        return None
    legs = _legs_with_dates(state)
    if not legs:
        return None
    cached = _restore_train_payload(conversation_id, legs, saved)
    if _has_real_station_options(cached):
        return cached

    # 只修用户点的那一段
    if cached and segment_id:
        try:
            index = int(segment_id.lstrip("s")) - 1
        except ValueError:
            index = -1
        target = next((seg for seg in cached.segments if seg.segment_id == segment_id), None)
        if target is not None and 0 <= index < len(legs):
            fresh = await build_train_segment(legs[index], segment_id)  # 只打一次 12306
            target.from_station_options = fresh.from_station_options  # 修车站选项
            target.to_station_options = fresh.to_station_options
            target.train_list = fresh.train_list  # 候选也一起换新
            target.full_train_list = fresh.full_train_list
            target.query_status = fresh.query_status
            target.query_message = fresh.query_message
            target.queried_at = fresh.queried_at
            _PAYLOAD_CACHE.store(cached, conversation_id)
            _SIG_CACHE.store(conversation_id, leg_signature(legs), cached)
            app_logger.info(f"♻️ 高铁旧卡片只修复了 {segment_id} 一段（其余段沿用原候选）")
            return cached

    app_logger.info("♻️ 高铁旧卡片车站数据缺失或已污染，按当前会话状态重新查询")
    rebuilt = await build_train_multi_segment_payload(legs, cache_key=conversation_id)
    if cached:
        # 修复历史站点选项时保留各段既有的候选和版本。
        for segment, fresh in zip(cached.segments, rebuilt.segments):
            segment.from_station_options = fresh.from_station_options
            segment.to_station_options = fresh.to_station_options
        rebuilt = cached
        _PAYLOAD_CACHE.store(rebuilt, conversation_id)
    _SIG_CACHE.store(conversation_id, leg_signature(legs), rebuilt)
    return rebuilt


def _pick_best(options: list[Any], role: str = "out", seed: int = 0) -> Optional[Any]:  # 代码代选一个车次
    """自动模式挑一趟：在买得到票的车里，按综合分（历时 + 票价/10）加出发时段挑（见 base/selection.py）

    role：这一段是去程、中间段还是返程；seed：随机种子（会话 id + 段号算的，同一段每次挑的一样）
    """
    from app.capabilities.base.selection import pick  # 放函数里 import
    # 买不买得到用 ticket_available 判断（候补也算能买）。一趟都买不到就返回 None，
    # 不能硬挑一趟买不到的车，再告诉用户"已经选好了"
    avail = [o for o in options if ticket_available(o.ticketStatus)]
    return pick(avail, lambda o: o.startTime,  # 只在买得到的车里挑
                # 打分和段的类型、种子
                lambda o: train_score(duration_to_minutes(o.duration), float(o.price)), role, seed)


def _auto_criteria(state: dict, segment) -> TrainSearchCriteria:
    saved = (state.get("leg_search_preferences") or {}).get(segment.segment_id)
    if saved:
        return TrainSearchCriteria.model_validate(saved)
    text = str((state.get("user_requirement") or {}).get("special_needs") or "")
    recent = next((str(getattr(m, "content", "") or "") for m in reversed(state.get("messages") or [])
                   if getattr(m, "type", None) == "human"), "")
    text = f"{text} {recent}"
    match = re.search(r"([01]?\d|2[0-3])(?:(?:[:：](\d{2}))|点)\s*[-~—到至]\s*"
                      r"([01]?\d|2[0-3])(?:(?:[:：](\d{2}))|点)", text)
    start = f"{int(match.group(1)):02d}:{match.group(2) or '00'}" if match else None
    end = f"{int(match.group(3)):02d}:{match.group(4) or '00'}" if match else None
    from_station = next((x for x in segment.from_station_options if x.name in text), None)
    to_station = next((x for x in segment.to_station_options if x.name in text), None)
    return TrainSearchCriteria(from_station_code=from_station.code if from_station else None,
                               to_station_code=to_station.code if to_station else None,
                               departure_time_start=start, departure_time_end=end)


def _filter_for_criteria(segment, criteria: TrainSearchCriteria) -> list[Any]:
    from_name = next((x.name for x in segment.from_station_options if x.code == criteria.from_station_code), None)
    to_name = next((x.name for x in segment.to_station_options if x.code == criteria.to_station_code), None)
    return [x for x in segment.train_list
            if (not criteria.departure_time_start or x.startTime >= criteria.departure_time_start)
            and (not criteria.departure_time_end or x.startTime <= criteria.departure_time_end)
            and (not from_name or x.startStation == from_name) and (not to_name or x.endStation == to_name)
            and (not criteria.seat_type or x.seatType == criteria.seat_type)]


async def auto_select_train_legs(conversation_id: str, state: dict) -> list[str]:  # 全程交给 AI 时由代码选好各段
    """自动模式：不弹卡片，代码把每段都选好，然后进入住宿步

    返回每段选中的文字；返回空列表表示没选全、没往下走
    """
    legs = _legs_with_dates(state)  # 取交通段
    if not legs:  # 没有交通段
        return []  # 返回空列表
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    from app.capabilities.base.selection import leg_role, seed_of  # 放函数里 import
    n = len(payload.segments)  # 一共几段
    # 每段代选一个，种子由会话和段号算
    picks = [_pick_best(_filter_for_criteria(seg, _auto_criteria(state, seg)), leg_role(i, n),
                        seed_of(conversation_id, seg.segment_id, seg.date))
             for i, seg in enumerate(payload.segments)]  # 每一段
    # 某段没有能买的车就记 None，后面看到段数不够就不往下走
    ledger = fill_ledger(legs, [(_fmt_option(b), b.price) if b else None for b in picks])
    if len(ledger.selections) != len(legs):  # 有段没选上
        # 记一条
        app_logger.warning(f"⚠️ 自动模式代选不完整（{len(ledger.selections)}/{len(legs)} 段有候选），本轮不推进")
        return []  # 这一轮不推进，不能硬选一趟买不到的
    await commit_legs(conversation_id, "train", ledger)  # 写进状态，进入住宿步
    # 记一条
    app_logger.info(f"✅ 自动模式已代选 {len(legs)} 段高铁（耗时+价格+出发时段），推进到住宿步")
    return ledger.texts  # 返回每段的文字


async def advance_zero_leg(conversation_id: str) -> bool:  # 本地游玩：没有交通，直接跳到住宿步
    """本地游玩（出发地就是目的地）没有城际交通：代码直接把步骤推到住宿步，不让模型在交通步空转、编车次"""
    agent, config, _ = await get_agent_and_state(conversation_id)  # 取 Agent 和状态
    try:  # 写状态可能失败
        # selected_transport 必须写上：住宿步、行程步都要求它有值，缺了下一轮就报错。
        # 写 "local"，意思就是没有城际交通
        await agent.aupdate_state(config, {
            "current_step": "accommodation_planning",  # 进入住宿步
            "selected_transport": "local",  # 交通方式记成 local，后面的 requires 要它有值
            "selected_transport_legs": [],  # 没有交通段
            # 清掉旧票价：用户可能之前选过别的交通又回退了
            "leg_prices": {},
        })  # 状态更新写完了
        app_logger.info("🚕 零段直通：无城际交通段（出发地=目的地），已由代码推进至住宿步")  # 记一条
        return True  # 成功
    except Exception as exc:  # 写失败了
        app_logger.warning(f"⚠️ 零段直通推进失败（不影响流程继续）：{exc}")  # 记一条
        return False  # 失败不影响流程继续


_LEG_UNAVAILABLE = "实时班次暂不可用（可现场购票/改期）"  # 查不到车时写的说明


async def apply_train_selection(  # 处理高铁卡片的提交
    conversation_id: str, payload: TrainSubmitPayload,
    saved: TrainMultiSegmentPayload | None = None,
) -> TrainSubmitResult:  # 返回提交结果
    """前端提交卡片：检查提交的内容，记下每段选了哪一班，进入住宿步（不检查换乘时间）"""
    agent, config, state = await get_agent_and_state(conversation_id)
    legs = _legs_with_dates(state)
    cached = _restore_train_payload(conversation_id, legs, saved)
    result = validate_train_submission(payload, cache_key=conversation_id)  # 先核对提交的内容
    if not result.ok:  # 不合法
        return result  # 直接返回错误
    done = step_guard(state, TrainSubmitResult, payload, "车次")     # 不在交通步：要么当成功返回，要么拒绝
    if done and not done.ok:
        return done  # 直接返回
    entries = chosen_entries(legs, cached, payload,  # 把选择对回候选
                             lambda seg: seg.train_list, _fmt_option, _LEG_UNAVAILABLE)  # 取候选列表和格式化的函数
    ledger = fill_ledger(legs, entries)  # 整理成三份记录
    if not legs or len(ledger.selections) != len(legs):  # 有段没对上
        return TrainSubmitResult(  # 返回错误
            ok=False, code="INCOMPLETE",  # 结果码
            # 提示语
            msg=f"提交的车次未能覆盖全部行程段（应 {len(legs)} 段，匹配 {len(ledger.selections)} 段），"
                f"请在卡片里重新选择后提交",  # 提示语接上一行
        )  # 返回写完了
    if done:
        if state.get("selected_transport") == "train" and state.get("leg_selections") == ledger.selections:
            return done
        return TrainSubmitResult(ok=False, code="STEP_MISMATCH", msg="交通已确认，请查看会话中的确认结果")
    await commit_legs(conversation_id, "train", ledger, (agent, config))  # 写进状态，进入住宿步
    app_logger.info(f"✅ 多段高铁已提交并落库：{len(legs)} 段，推进到住宿步")  # 记一条
    return TrainSubmitResult(  # 返回成功
        ok=True, code="OK",  # 结果码
        msg=f"已确认 {len(legs)} 段高铁车次，继续为您规划住宿与行程",  # 提示语
        accepted=list(payload.segments),  # 确认下来的内容
        texts=ledger.texts,  # 把每段选的车次带回去，接口那边用它接着跑住宿步
    )  # 返回写完了


async def requery_train_segment(
    conversation_id: str, request: TrainRequeryRequest,
    saved: TrainMultiSegmentPayload | None = None,
    *, save_card: Callable[[TrainMultiSegmentPayload], Awaitable[None]] | None = None,
) -> TrainRequeryResult:
    """段级重查入口：检查当前步骤，并把本次条件写进当前会话状态。"""
    agent, config, state = await get_agent_and_state(conversation_id)
    if state.get("current_step") != "transport_planning":
        return TrainRequeryResult(ok=False, code="STEP_MISMATCH", msg="当前已不在交通规划步骤，不能修改旧卡片")
    await ensure_train_requery_payload(conversation_id, saved, state=state, segment_id=request.segment_id)
    result = await _requery_cached_segment(conversation_id, request.segment_id,
                                           request.candidate_version, request.criteria, save_card=save_card)
    if result.code in ("OK", "NO_MATCH", "NO_AVAILABLE_TICKET"):
        prefs = dict(state.get("leg_search_preferences") or {})
        prefs[request.segment_id] = request.criteria.model_dump()
        try:
            await agent.aupdate_state(config, {"leg_search_preferences": prefs})
        except Exception:
            app_logger.exception("高铁候选已保存，但会话筛选偏好更新失败")
    return result

__all__ = [  # 对外公开的名字
    "train_mode_requested",  # 是不是走高铁
    "multi_leg_train",  # 要不要发卡片
    "emit_train_skill_ui",  # 推卡片
    "auto_select_train_legs",  # 代选
    "apply_train_selection",  # 处理提交
    "ensure_train_requery_payload",  # 恢复旧卡片的真实站点与候选缓存
    "build_lead_text",  # 卡片上面那句话
    "requery_train_segment",
]  # 列表写完了
