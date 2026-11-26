"""多段航班卡片：交通步选航班时，由这里接上状态机

和多段高铁（train_flow）一模一样，只是数据换成了航班：
  1. emit_flight_skill_ui   手动模式：同时查全部段，把卡片推给前端
  2. auto_select_flights    自动模式：不弹卡片，代码挑价格低的，然后进入住宿步
  3. apply_flight_selection 前端提交卡片：检查提交的内容，记下每段选了哪一班，进入住宿步（不检查时间）

高铁优先：高铁和航班都勾了，就走高铁卡片，这里的 flight_card_mode 返回 False
"""
from typing import Any, Optional  # 类型提示

# 公共基座：缓存、取状态、算段号
from app.capabilities.base import SignatureCache, get_agent_and_state, leg_signature, legs_with_dates
from app.capabilities.base.transport import (  # 固定流程的几个函数
    # 查缓存、记选择、发卡片、看步骤
    cached_payload, chosen_entries, commit_legs, fill_ledger, is_mixed_transport, legs_for_mode, mode_requested, push_card, step_guard,
)  # 导入写完了
from app.capabilities.flight_multi_segment.flight_agent_tool import (  # 查询和核对
    build_flight_multi_segment_payload,  # 查全部航段
    _PAYLOAD_CACHE,  # 提交核对用的缓存
    get_cached_payload,  # 取缓存的卡片
    validate_flight_submission,  # 提交时核对
)  # 导入写完了
from app.capabilities.flight_multi_segment.flight_skill_schema import (  # 卡片的几个结构
    FLIGHT_MULTI_SEGMENT_SKILL,  # 卡片名字
    FlightLeg,  # 一段的查询参数
    FlightMultiSegmentPayload,  # 整张卡片
    FlightSubmitPayload,  # 提交的内容
    FlightSubmitResult,  # 提交的结果
)  # 导入写完了
from app.capabilities.train_multi_segment.train_flow import train_mode_requested  # 高铁优先，发航班卡片前要问它
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 表单里的交通方式可能是中文，也可能是模型转成的英文，两种都认
_FLIGHT_WORDS = {"flight", "航班", "飞机", "航班/飞机", "飞机/航班"}


def flight_mode_requested(state: dict) -> bool:  # 表单勾了航班，或者已经选定了航班
    """表单勾了航班，或者已经选定了航班"""
    return mode_requested(state, "flight", _FLIGHT_WORDS)  # 公共判断，只换了参数


def _legs_with_dates(state: dict) -> list[FlightLeg]:  # 把交通段转成航班的查询参数
    """只查属于航班的段；leg_modes 为空时等于原来的全部段"""
    return [FlightLeg(from_=frm, to=to, travel_date=day) for frm, to, day in legs_for_mode(state, "flight")]


def flight_card_mode(state: dict) -> bool:  # 要不要发航班卡片
    """要不要发航班卡片：有航班段，而且（混合交通 或 没选高铁）"""
    mixed = is_mixed_transport(state)  # 混合交通时各发各的卡片
    return (  # 三个条件都要满足
        flight_mode_requested(state)  # 有航班段
        and (mixed or not train_mode_requested(state))  # 单方式时高铁优先
        and len(_legs_with_dates(state)) >= 1  # 至少有一段交通
    )  # 判断写完了

def flight_unreachable_cities(state: dict) -> list[str]:  # 找出没机场的城市：要改成高铁
    """航班根本没法查时，返回是哪几座城拖累的（按出现顺序去重）；只要有一段能查就返回空列表

    怎么判断：每一段都至少有一头不在 _CITY_AIRPORT 里（比如苏州没有民用机场）。
    这时 _query_one_leg 每段都会跳过不查，结果一定是空的，重试也没用。
    这样能分清"根本没法查"和"数据源这次没返回"：前一种直接改成高铁并说明，后一种提示用户稍后再试。
    只要有一段两头都有机场码，就照常发卡片，查不了的那几段在卡片上显示成灰色
    """
    from app.tools.mcp_parsers import _CITY_AIRPORT  # 放函数里 import
    legs = _legs_with_dates(state)  # 取航段
    # 没有航段，或者至少有一段两头都有机场，就不降级
    if not legs or any(leg.from_ in _CITY_AIRPORT and leg.to in _CITY_AIRPORT for leg in legs):
        return []  # 不降级
    out: list[str] = []  # 结果放这
    for leg in legs:  # 每段
        for city in (leg.from_, leg.to):  # 起点和终点都看
            if city not in _CITY_AIRPORT and city not in out:  # 没机场，也没记过
                out.append(city)  # 记下来
    return out  # 交回没机场的城市


def unreachable_flight_legs(state: dict) -> list[str]:
    """返回航班段里不可达的段名（某一段两头有一头没机场）；混合交通时只降级这些段"""
    from app.tools.mcp_parsers import _CITY_AIRPORT

    return [
        f"{leg.from_}→{leg.to}"
        for leg in _legs_with_dates(state)
        if not (leg.from_ in _CITY_AIRPORT and leg.to in _CITY_AIRPORT)
    ]


def _fmt_option(opt: Any) -> str:  # 把一个候选写成一行文字
    """把一班航班写成一行文字，比如 "CA1501 08:00-10:10 900元"，行程步直接拿来用

    有票价就写上，给人看的；预算用的是另外存的 leg_prices，不从这行字里抠。查不到票价就不写，不编
    """
    # 航班号、时刻、起降机场
    base = f"{opt.flight_no} {opt.dep_time}-{opt.arr_time} {opt.dep_airport}→{opt.arr_airport}"
    price = float(getattr(opt, "price", 0) or 0)  # 取价格
    return f"{base} {price:g}元" if price > 0 else base  # 有价才写价格，不写 0 元


async def emit_flight_skill_ui(  # 把航班卡片推给前端
    stream: Any, conversation_id: str, state: dict  # 事件流、会话 id、当前状态
) -> tuple[Optional[FlightMultiSegmentPayload], str]:  # 返回卡片和状态
    """手动模式：同时查全部段，把卡片推给前端

    返回 (payload, status)，调用方按 status 决定回复写什么：
      pushed    已经推了卡片
      empty     每段都没查到航班，没推卡片（要老实告诉用户）
      skipped   这次不走航班卡片（没选航班 / 同时选了高铁 / 0 段）
    """
    if not flight_card_mode(state):  # 这一轮不发航班卡片
        return None, "skipped"  # 跳过
    legs = _legs_with_dates(state)  # 取航段
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    if not any(seg.flight_list for seg in payload.segments):  # 每段都没航班
        app_logger.warning("⚠️ 交通步多段航班全部为空，本次不下发选择卡片（避免空卡片）")  # 记一条
        return None, "empty"  # 不推空卡片
    push_card(stream, FLIGHT_MULTI_SEGMENT_SKILL, payload,  # 推卡片
              f"✈️ 已下发多段航班选择卡片：{len(payload.segments)} 段"  # 日志文字
              f"（各段候选 {[len(s.flight_list) for s in payload.segments]}）")  # 每段几个候选
    return payload, "pushed"  # 告诉执行器推出去了


def build_lead_text(payload: Optional[FlightMultiSegmentPayload]) -> str:  # 卡片上面那句话，还要说明票价的情况
    """卡片上面那句提示，固定的话，不让模型自己写"""
    n = len(payload.segments) if payload else 0  # 有几段
    # 告诉用户查到了
    text = (f"已为您**并行查询**到全部 {n} 段航班的实时班次（段与段同时查询，未做先后校验）。"
            f"请在下方卡片中依次选定每一段航班，确认无误后一次提交。\n")  # 请用户选好再提交
    # 票价怎么说由代码定：有价就说有价，没价就说清楚为什么没价，
    #   免得模型自己编一个价，或者说得含糊让用户以为不要钱
    segs = list(payload.segments) if payload else []
    priced = sum(1 for s in segs for o in s.flight_list if o.price > 0)  # 有票价的班数
    total = sum(len(s.flight_list) for s in segs)  # 总班数
    if total and priced == 0:  # 一班都没有票价
        # 照实说，显示"待定"
        text += "（本次票价数据源暂未返回报价，卡片内票价显示为「待定」，请以航司官方渠道为准。）\n"
    elif total and priced < total:  # 只有部分有票价
        text += f"（{total} 班中 {priced} 班取到实时票价，其余显示「待定」。）\n"  # 说清楚多少班有价
    return text  # 交回这句话



# 同一个会话、同一批段，后面几轮直接用查过的结果，不再重复查航班
_SIG_CACHE: SignatureCache[FlightMultiSegmentPayload] = SignatureCache("flight")


def _any_has_options(payload: FlightMultiSegmentPayload) -> bool:  # 判断查询结果值不值得缓存
    """每一段要么查到了航班，要么本来就查不了（城市没有机场码），才缓存

    以前"有一段查到就缓存"：另一段如果是临时失败（MCP 包装层把失败转成说明文字，解析出 0 班），
    空段也跟着缓存，这个会话后面重试永远是空的
    """
    from app.tools.mcp_parsers import _CITY_AIRPORT  # 放函数里 import
    return any(seg.flight_list for seg in payload.segments) and all(  # 至少一段有航班，而且有机场的段都查到了
        seg.flight_list or not (_CITY_AIRPORT.get(seg.from_) and _CITY_AIRPORT.get(seg.to))  # 没机场的段本来就查不到，不算不完整
        for seg in payload.segments)  # 判断写完了


# 查数据，优先用缓存
async def _payload_for(conversation_id: str, legs: list[FlightLeg]) -> FlightMultiSegmentPayload:
    """同一会话同一批段只查一次；每段都是空的就不缓存，下一轮再查"""
    return await cached_payload(  # 走公共的缓存流程
        _SIG_CACHE, _PAYLOAD_CACHE, conversation_id, leg_signature(legs),  # 两个缓存、会话 id、路线签名
        # 没命中就真的去查
        lambda: build_flight_multi_segment_payload(legs, cache_key=conversation_id), _any_has_options,
    )  # 调用写完了

def _pick_best(options: list[Any], role: str = "out", seed: int = 0) -> Optional[Any]:  # 代码代选一个航班
    """自动模式挑一班：飞行时间 + 票价（价格未知的排在有价格的后面）加出发时段，见 base/selection.py"""
    from app.capabilities.base.selection import pick  # 放函数里 import
    from app.capabilities.flight_multi_segment.flight_agent_tool import flight_option_score  # 放函数里 import
    return pick(options, lambda o: o.dep_time, flight_option_score, role, seed)  # 按发车时段、打分和种子挑


async def auto_select_flights(conversation_id: str, state: dict) -> list[str]:  # 全程交给 AI 时由代码选好各段
    """自动模式：不弹卡片，代码每段挑一班便宜的，然后进入住宿步

    返回每段选中的文字；返回空列表表示没选全、没往下走
    """
    legs = _legs_with_dates(state)  # 取航段
    if not legs:  # 没有航段
        return []  # 返回空列表
    payload = await _payload_for(conversation_id, legs)  # 查数据，优先用缓存
    from app.capabilities.base.selection import leg_role, seed_of  # 放函数里 import
    n = len(payload.segments)  # 一共几段
    # 每段代选一个，种子由会话和段号算
    picks = [_pick_best(list(seg.flight_list), leg_role(i, n), seed_of(conversation_id, seg.segment_id, seg.date))
             for i, seg in enumerate(payload.segments)]  # 每一段
    # 航班票价经常查不到（时刻表接口不给价）：fill_ledger 不记 0 元，不能拿 0 当真实价格
    ledger = fill_ledger(legs, [(_fmt_option(b), b.price) if b else None for b in picks])
    if len(ledger.selections) != len(legs):  # 有段没选上
        # 记一条
        app_logger.warning(f"⚠️ 自动模式航班代选不完整（{len(ledger.selections)}/{len(legs)} 段有候选），本轮不推进")
        return []  # 这一轮不推进
    await commit_legs(conversation_id, "flight", ledger)  # 写进状态，进入住宿步
    # 记一条
    app_logger.info(f"✅ 自动模式已代选 {len(legs)} 段航班（价格+飞行时间+出发时段），推进到住宿步")
    return ledger.texts  # 返回每段的文字

_LEG_UNAVAILABLE = "实时班次暂不可用（可现场购票/改期）"  # 查不到航班时写的说明


async def apply_flight_selection(  # 处理航班卡片的提交
    conversation_id: str, payload: FlightSubmitPayload  # 会话 id 和用户提交的内容
) -> FlightSubmitResult:  # 返回提交结果
    """前端提交卡片：检查提交的内容，记下每段选了哪一班，进入住宿步（不检查航班时间）"""
    result = validate_flight_submission(payload, cache_key=conversation_id)  # 先核对提交的内容
    if not result.ok:  # 不合法
        return result  # 直接返回错误
    agent, config, state = await get_agent_and_state(conversation_id)  # 取 Agent 和状态
    done = step_guard(state, FlightSubmitResult, payload, "航班")     # 不在交通步：要么当成功返回，要么拒绝
    if done:  # 已经提交过，或者步骤不对
        return done  # 直接返回
    legs = _legs_with_dates(state)  # 取航段
    entries = chosen_entries(legs, get_cached_payload(conversation_id), payload,  # 把选择对回候选
                             lambda seg: seg.flight_list, _fmt_option, _LEG_UNAVAILABLE)  # 取候选列表和格式化的函数
    ledger = fill_ledger(legs, entries)  # 整理成三份记录
    if not legs or len(ledger.selections) != len(legs):  # 有段没对上
        return FlightSubmitResult(  # 返回错误
            ok=False, code="INCOMPLETE",  # 结果码
            # 提示语
            msg=f"提交的航班未能覆盖全部行程段（应 {len(legs)} 段，匹配 {len(ledger.selections)} 段），"
                f"请在卡片里重新选择后提交",  # 提示语接上一行
        )  # 返回写完了
    await commit_legs(conversation_id, "flight", ledger, (agent, config))  # 写进状态，进入住宿步
    app_logger.info(f"✅ 多段航班已提交并落库：{len(legs)} 段，推进到住宿步")  # 记一条
    return FlightSubmitResult(  # 返回成功
        ok=True, code="OK",  # 结果码
        msg=f"已确认 {len(legs)} 段航班，继续为您规划住宿与行程",  # 提示语
        accepted=list(payload.segments),  # 确认下来的内容
        texts=ledger.texts,  # 把每段选的航班带回去，接口那边用它接着跑住宿步
    )  # 返回写完了


__all__ = [  # 对外公开的名字
    "flight_mode_requested",  # 有没有选航班
    "flight_card_mode",  # 要不要发卡片
    "emit_flight_skill_ui",  # 推卡片
    "auto_select_flights",  # 代选
    "apply_flight_selection",  # 处理提交
    "build_lead_text",  # 卡片上面那句话
]  # 列表写完了