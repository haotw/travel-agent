"""多段自驾卡片：交通步选自驾时，由这里接上状态机

和多段航班（flight_flow）一样，只是数据换成了高德驾车路线，而且用户只需要确认：
  1. emit_driving_skill_ui    手动模式：同时查全部段，把卡片推给前端
  2. auto_select_driving      自动模式：不用选，路线都查到了就直接记下来，进入住宿步
  3. apply_driving_selection  前端提交卡片：检查提交的内容，记下每段路线，进入住宿步（不检查时间和路线）

顺序是 高铁 > 航班 > 自驾：勾了好几种时，排在前面的那种接手，这里的 driving_card_mode 返回 False。
和航班、高铁唯一的区别：每段只给一条高德默认的路线，用户不能挑，只能整批确认
"""
from typing import Any, Optional  # 类型提示

# 公共基座：缓存、取状态、算段号
from app.capabilities.base import SignatureCache, get_agent_and_state, leg_signature, legs_with_dates
from app.capabilities.base.transport import (  # 固定流程的几个函数
    cached_payload, commit_legs, fill_ledger, mode_requested, push_card, step_guard,  # 查缓存、记选择、发卡片、看步骤
)  # 导入写完了
from app.capabilities.driving_multi_segment.driving_agent_tool import (  # 查询和核对
    build_driving_multi_segment_payload,  # 查全部交通段
    _PAYLOAD_CACHE,  # 提交核对用的缓存
    get_cached_payload,  # 取缓存的卡片
    validate_driving_submission,  # 提交时核对
)  # 导入写完了
from app.capabilities.driving_multi_segment.driving_skill_schema import (  # 卡片的几个结构
    DRIVING_MULTI_SEGMENT_SKILL,  # 卡片名字
    DrivingLeg,  # 一段的查询参数
    DrivingMultiSegmentPayload,  # 整张卡片
    DrivingSegment,  # 一段的数据
    DrivingSubmitPayload,  # 提交的内容
    DrivingSubmitResult,  # 提交的结果
)  # 导入写完了
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 表单里的交通方式可能是中文，也可能是模型转成的英文，两种都认
_DRIVING_WORDS = {"driving", "自驾", "开车", "驾车", "自驾/开车"}


def driving_mode_requested(state: dict) -> bool:  # 表单勾了自驾，或者已经选定了自驾
    """表单勾了自驾，或者已经选定了自驾"""
    return mode_requested(state, "driving", _DRIVING_WORDS)  # 公共判断，只换了参数


def _legs_with_dates(state: dict) -> list[DrivingLeg]:  # 把交通段转成自驾的查询参数
    """每一段和这一段哪天走（日期怎么算见 base.legs_with_dates，这里只是包成 DrivingLeg）

    自驾不看发车时刻，日期只是显示用；算不出来就空着
    """
    # 每段一个 DrivingLeg
    return [DrivingLeg(from_=frm, to=to, travel_date=day) for frm, to, day in legs_with_dates(state)]


def driving_card_mode(state: dict) -> bool:  # 要不要发自驾卡片
    """要不要发自驾卡片：选了自驾、高铁和航班都没选（自驾排最后），而且至少有一段交通"""
    from app.capabilities.flight_multi_segment.flight_flow import flight_mode_requested  # 放函数里 import，免得循环导入
    from app.capabilities.train_multi_segment.train_flow import train_mode_requested  # 放函数里 import
    return (  # 条件都要满足
        driving_mode_requested(state)  # 选了自驾
        and not train_mode_requested(state)     # 顺序是 高铁 > 航班 > 自驾：高铁、航班都没勾才轮到自驾
        and not flight_mode_requested(state)  # 航班也没选
        and len(_legs_with_dates(state)) >= 1  # 至少有一段交通
    )  # 判断写完了


def _fmt_route(seg: DrivingSegment) -> str:  # 把一段路线写成一行文字
    """把一段路线写成一行文字（没有车次号，就写"自驾 距离 耗时"），行程步直接拿来用"""
    dist = f"{seg.distance_km:g}km" if seg.distance_km > 0 else "距离未知"  # 有距离写距离
    dur = seg.duration_text or "耗时未知"  # 有耗时写耗时
    return f"自驾 {dist} {dur}"  # 拼起来


async def emit_driving_skill_ui(  # 把自驾卡片推给前端
    stream: Any, conversation_id: str, state: dict  # 事件流、会话 id、当前状态
) -> tuple[Optional[DrivingMultiSegmentPayload], str]:  # 返回卡片和状态
    """手动模式：同时查全部段，把卡片推给前端

    返回 (payload, status)，调用方按 status 决定回复写什么：
      pushed    已经推了卡片
      empty     每段都没查到路线，没推卡片（要老实告诉用户）
      skipped   这次不走自驾卡片（没选自驾 / 选了高铁或航班 / 0 段）
    """
    if not driving_card_mode(state):  # 这一轮不发
        return None, "skipped"  # 跳过
    legs = _legs_with_dates(state)  # 取交通段
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    if not any(seg.ok for seg in payload.segments):  # 每段都没路线
        # 记一条
        app_logger.warning("⚠️ 交通步多段自驾路线全部为空，本次不下发确认卡片（避免空卡片）")
        return None, "empty"  # 不推空卡片
    push_card(stream, DRIVING_MULTI_SEGMENT_SKILL, payload,  # 推卡片
              # 日志文字
              f"🚗 已下发多段自驾确认卡片：{len(payload.segments)} 段（各段 ok={[s.ok for s in payload.segments]}）")
    return payload, "pushed"  # 告诉执行器推出去了


def build_lead_text(payload: Optional[DrivingMultiSegmentPayload]) -> str:  # 卡片上面那句话
    """卡片上面那句提示，固定的话，不让模型自己写"""
    n = len(payload.segments) if payload else 0  # 有几段
    return (f"已为您**并行查询**到全部 {n} 段自驾路线（每段均为高德默认策略的最优路线，"  # 告诉用户查到了
            f"不可选策略）。请在下方卡片中逐段核对，确认无误后一次提交。\n")  # 请用户核对后提交


# 同一个会话、同一批段，后面几轮直接用查过的结果，不再重复查高德
_SIG_CACHE: SignatureCache[DrivingMultiSegmentPayload] = SignatureCache("driving")


def _any_ok(payload: DrivingMultiSegmentPayload) -> bool:  # 判断查询结果值不值得缓存
    """每一段都查到路线才缓存（有一段临时失败就不缓存，下一轮重查这一批）

    以前"有一段查到就缓存"，失败的那段被一起缓存，这个会话里再也不重查
    """
    return all(seg.ok for seg in payload.segments)  # 每段都查到才算完整


async def _payload_for(  # 查数据，优先用缓存
    conversation_id: str, legs: list[DrivingLeg]  # 会话 id 和各段参数
) -> DrivingMultiSegmentPayload:  # 返回卡片
    """同一会话同一批段只查一次；每段都失败就不缓存，下一轮再查"""
    return await cached_payload(  # 走公共的缓存流程
        _SIG_CACHE, _PAYLOAD_CACHE, conversation_id, leg_signature(legs),  # 两个缓存、会话 id、路线签名
        # 没命中就真的去查
        lambda: build_driving_multi_segment_payload(legs, cache_key=conversation_id), _any_ok,
    )  # 调用写完了

async def auto_select_driving(conversation_id: str, state: dict) -> list[str]:  # 全程交给 AI 时由代码确认各段路线
    """自动模式：不用选，路线都查到了就直接记下来，进入住宿步

    返回每段的文字；返回空列表表示没查全、没往下走
    """
    legs = _legs_with_dates(state)  # 取交通段
    if not legs:  # 没有交通段
        return []  # 返回空列表
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    # 自驾不用选：每段都查到路线才往下走，有一段没查到就不走（交给调用方老实说明）
    ledger = fill_ledger(legs, [(_fmt_route(seg), 0) if seg.ok else None for seg in payload.segments])
    if len(ledger.selections) != len(legs):  # 有段没路线
        # 记一条
        app_logger.warning(f"⚠️ 自动模式自驾路线不完整（{len(ledger.selections)}/{len(legs)} 段可查），本轮不推进")
        return []  # 这一轮不推进
    # 自驾没有票价，写进去的 leg_prices 是空字典：从高铁、航班改成自驾时，上一次的票价就清掉了
    await commit_legs(conversation_id, "driving", ledger)
    app_logger.info(f"✅ 自动模式已确认 {len(legs)} 段自驾路线（默认策略），推进到住宿步")  # 记一条
    return ledger.texts  # 返回每段的文字


# 以前抄了高铁那句"可现场购票/改期"，放在自驾上说不通
_LEG_UNAVAILABLE = "实时路线暂不可用（出发前可在导航里重新规划）"


async def apply_driving_selection(  # 处理自驾卡片的提交
        conversation_id: str, payload: DrivingSubmitPayload  # 会话 id 和用户提交的内容
) -> DrivingSubmitResult:  # 返回提交结果
    """前端提交卡片：记下每段路线，进入住宿步（只是确认，不做别的检查）"""
    result = validate_driving_submission(payload, cache_key=conversation_id)  # 先核对提交的内容
    if not result.ok:  # 不合法
        return result  # 直接返回错误
    agent, config, state = await get_agent_and_state(conversation_id)  # 取 Agent 和状态
    done = step_guard(state, DrivingSubmitResult, payload, "自驾路线")     # 不在交通步：要么当成功返回，要么拒绝
    if done:  # 已经提交过，或者步骤不对
        return done  # 直接返回
    legs = _legs_with_dates(state)  # 取交通段
    cached = get_cached_payload(conversation_id)  # 取缓存的卡片
    by_id = {seg.segment_id: seg for seg in (cached.segments if cached else [])}  # 按段号建索引
    # 自驾只是确认，没有 option_id：查到路线的段照实记下，没查到的（卡片上是灰的）先占个位
    segs = [by_id.get(f"s{index + 1}") for index in range(len(legs))]
    # 整理成三份记录；过路费恒为 0，所以价格都是 0
    ledger = fill_ledger(legs, [None if seg is None else (_fmt_route(seg) if seg.ok else _LEG_UNAVAILABLE, 0)
                                for seg in segs])  # 每一段
    if not legs or len(ledger.selections) != len(legs):  # 有段没对上
        return DrivingSubmitResult(  # 返回错误
            ok=False, code="INCOMPLETE",  # 结果码
            # 提示语
            msg=f"提交的自驾路线未能覆盖全部行程段（应 {len(legs)} 段，可确认 {len(ledger.selections)} 段），"
                f"请稍后在卡片里重新确认后提交",  # 提示语接上一行
        )  # 返回写完了
    await commit_legs(conversation_id, "driving", ledger, (agent, config))  # 写进状态，进入住宿步
    app_logger.info(f"✅ 多段自驾已提交并落库：{len(legs)} 段，推进到住宿步")  # 记一条
    return DrivingSubmitResult(  # 返回成功
        ok=True, code="OK",  # 结果码
        msg=f"已确认 {len(legs)} 段自驾路线，继续为您规划住宿与行程",  # 提示语
        accepted=list(payload.segments),  # 确认下来的内容
        texts=ledger.texts,  # 把每段的路线带回去，接口那边用它接着跑住宿步
    )  # 返回写完了


__all__ = [  # 对外公开的名字
    "driving_mode_requested",  # 有没有选自驾
    "driving_card_mode",  # 要不要发卡片
    "emit_driving_skill_ui",  # 推卡片
    "auto_select_driving",  # 代选
    "apply_driving_selection",  # 处理提交
    "build_lead_text",  # 卡片上面那句话
]  # 列表写完了