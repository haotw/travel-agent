"""改天数：用户说"改成 5 天""多玩一天"时，由代码改需求里的天数，并把跟着天数走的东西一起作废

天数一变，返程那天、每座城住几晚、行程、预算全都跟着变（都由 trip_schedule 按天数算），旧的车次和酒店不能留着用。所以：
- 只认用户原话（intent.requested_days），模型传的天数不算数；
- 多城天数下限照样卡（trip_schedule.day_floor），排不下就不改，如实告诉用户；
- 已经过了交通步的，回到交通步：清掉车次、酒店、行程、预算（交通方式保留），按新日期重新查；还没选交通的只改天数；
- 在 Agent 跑之前由代码一次写完状态，和 transport_switch_service 一个做法，模型不参与。
以前是模型调 summarize_budget_tool 传 travel_days 就地改：行程按新天数排，已订的返程车次、酒店日期还是旧的，
预算的住宿费却按新天数的晚数算
"""
from typing import Any  # Any：agent 类型不用写死

from app.core.metrics import TRAVEL_DAYS_CHANGES  # 改天数的计数器
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 还没选交通的步骤：改了天数也没有要作废的
_NO_BOOKING_STEPS = ("destination_recommendation", "transport_planning")
# 已经按天数订过东西的步骤：要回到交通步
_BOOKED_STEPS = ("accommodation_planning", "food_planning", "itinerary_generation", "budget_summarization")


def plan_days_change(state: dict, content: str) -> tuple[dict | None, str]:  # 只算要怎么改，不写状态，所以好单独测
    """纯函数：返回 (要写进状态的内容, 给用户看的那句话)。不用改返回 (None, "")；拦下了返回 (None, 拦下的原因)"""
    from app.services.transport_switch_service import _SYNTH_PREFIXES  # 卡片提交后代码拼的话，这些开头不算用户说的
    step = str(state.get("current_step") or "")  # 现在在哪一步
    text = str(content or "").strip()  # 用户原话
    if step not in _NO_BOOKING_STEPS + _BOOKED_STEPS or text.startswith(_SYNTH_PREFIXES):  # 不在这些步骤，或者是代码拼的话
        return None, ""            # 需求步由 record_requirement_tool 记；卡片提交后代码拼的那句话不是用户说的
    from app.core.intent import requested_days  # 从原话认天数
    from app.core.trip_schedule import day_floor  # 算天数下限
    req = dict(state.get("user_requirement") or {})  # 复制一份需求再改
    old = int(req.get("travel_days") or 0)  # 现在几天
    new = requested_days(text, old)  # 用户要改成几天
    if new is None or new == old:  # 没提或者没变
        return None, ""  # 不用改
    cities, need = day_floor(str(req.get("departure_city") or ""),  # 算目的地和天数下限
                             # 目的地优先用选定的
                             str(state.get("selected_destination") or req.get("destination") or ""))
    if new < max(need, 1):  # 改完排不下
        TRAVEL_DAYS_CHANGES.labels("refused").inc()  # 记指标
        why = f"{len(cities)} 个目的地至少需要 {need} 天" if need else "行程至少 1 天"  # 说明原因
        # 不改，并告诉用户
        return None, f"⚠️ 天数没有改：{why}，改成 {new} 天排不下，仍按 {old} 天安排。可以换个天数，或者减少目的地。"
    req["travel_days"] = new  # 写上新天数
    # 用户原来填写的每站天数总和已经不等于新总天数，清掉后恢复平均分配
    req["city_stays"] = []
    update: dict = {"user_requirement": req}  # 要写进状态的内容
    if step in _NO_BOOKING_STEPS:  # 还没订车票酒店
        return update, f"好的，行程天数已从 {old} 天改为 {new} 天。"  # 只改天数就行
    from app.core.state import CLEAR  # 放函数里 import
    from app.tools.rollback_tools import ALL_STEPS, STEP_STATE_FIELDS, _CLEAR_BY_MARK  # 回退工具的清理表，复用一份
    for s in ALL_STEPS[ALL_STEPS.index("transport_planning"):]:  # 从交通步往后每一步
        for f in STEP_STATE_FIELDS.get(s, []):  # 这一步的每个字段
            update[f] = CLEAR if f in _CLEAR_BY_MARK else None  # 清掉，日期变了都对不上了
    update.pop("selected_transport", None)     # 交通方式不变，只是日期变了
    update["current_step"] = "transport_planning"  # 回到交通步重新查
    # 说明为什么作废
    return update, (f"好的，行程天数已从 {old} 天改为 {new} 天。之前选好的车次和酒店是按 {old} 天的日期订的，"
                    # 提示语接上一行
                    f"和新天数对不上，已经作废；下面按新日期重新查询交通，选好后再重新选住宿、生成行程。")


# 执行改天数：写状态、记指标、返回说明
async def apply_days_change(agent: Any, config: dict, state: dict, content: str) -> tuple[str, bool]:
    """Agent 跑之前调：要改就一次写进状态。返回 (给用户看的那句话, 状态改了没有)；写失败只记日志，这一轮照常跑"""
    update, note = plan_days_change(state, content)  # 先算要怎么改
    if update is None:  # 不用改
        return note, False  # 把说明带回去
    try:  # 写状态可能失败
        from app.services.state_writer import write_state  # 放函数里 import
        await write_state(agent, config, update)  # 写进状态
    except Exception as exc:  # 写失败了
        TRAVEL_DAYS_CHANGES.labels("error").inc()  # 记指标
        app_logger.warning(f"⚠️ 改天数写状态失败（本轮按原天数继续）：{exc}")  # 记一条，这一轮按原天数继续
        return "", False  # 不说已改
    rescheduled = "current_step" in update  # 有没有回到交通步
    TRAVEL_DAYS_CHANGES.labels("rescheduled" if rescheduled else "updated").inc()  # 记指标
    # 记一条
    app_logger.info(f"📅 改天数：{(state.get('user_requirement') or {}).get('travel_days')} → "
                    f"{update['user_requirement']['travel_days']} 天"  # 新天数
                    # 有没有回到交通步
                    f"{'，已回到交通步重新查询（车次、酒店、行程、预算作废）' if rescheduled else ''}"
                    f"（用户原话：{str(content)[:40]}）")  # 用户原话，排查时看
    return note, True  # 交回说明，并告诉执行器状态改过了
