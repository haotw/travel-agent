"""目的地步里用户点名换城市（"我想换地方了，想去石家庄"）：由代码把需求里的目的地改好，再让 Agent 跑

目的地步还没确认目的地（selected_destination 是空的），代码补天气、算多城天数下限、提示词里的"需求里的目的地"
都读 user_requirement.destination。用户在这一步改了主意，这个字段不改的话，回复里补的还是旧城市的天气。
只认用户原话里点名的城市，还要有"想去/换成/改去……"这类说法（"上海和苏州哪个好"这种比较不算）；
"也想去苏州"是在原来的基础上加一座。和改天数、改交通方式一样，在 Agent 跑之前由代码写好
"""
from typing import Any, NamedTuple  # Any、NamedTuple：类型提示和带名字的元组

from app.utils.logger import app_logger  # 全项目共用的日志对象

_AFTER_DESTINATION = ("transport_planning", "accommodation_planning", "food_planning",  # 这些步骤都在目的地之后
                      "itinerary_generation", "budget_summarization")  # 接上一行


class DestinationResult(NamedTuple):  # 改目的地的结果，执行器按这几个字段走
    """apply_destination_wish 的结果"""
    wrote: bool = False   # 写过状态（执行器要重新取快照）
    note: str = ""        # 放在回复最前面的说明
    ask: str = ""         # 不为空：这一轮由代码直接问这句，不让模型跑
    entry: bool = False   # 这一轮按刚进入目的地步处理（补新城市的天气、写天数提醒）


def plan_destination_change(state: dict, content: str) -> tuple[dict | None, str, bool]:  # 目的地之后的步骤：加、换，还是先问一句
    """过了目的地步以后（交通、住宿、行程、预算）用户提到要去新城市

    返回 (要写进状态的内容, 给用户看的那句话, 是不是这一轮先问清楚、不让模型跑)；不处理返回 (None, \"\", False)。
    - 说清楚是加（\"也去/加上/增加到整个行程\"）还是换（\"换成/只去/换个地方\"）：回到目的地步，需求里的目的地改成加完或换完的，
      车次、酒店、行程、预算作废；这一轮模型接着在目的地步介绍城市，代码补天气、写天数提醒；
    - 没说清楚（\"我想去河北石家庄玩了\"）：行程先不动，记下这座城，由代码问一句是加进去还是换掉；
    - 上一轮问过，这一轮回答\"增加到整个行程\"\"换成石家庄\"\"加吧\"：按回答处理；\"多玩2天吧\"这种加天数的也算加
      （问的时候说的就是\"加进去还得再加天数\"）；答的是别的，就把记下的城市清掉，照常跑。
    - 说的是某一天（\"把第5天改成去石家庄\"）：不算说清楚了，先问一句，不能一句话把整趟车票酒店作废。
    以前这种话全交给模型：它让用户回\"从头来\"；用户回\"增加到整个行程\"，它把原来的行程又交了一遍，石家庄没加进去
    """
    # 放函数里 import
    from app.core.intent import (DEST_ADD_WORDS, DEST_REPLACE_WORDS, _hit, detect_intent, mentions_day, named_cities,
                                 pending_answer, requested_days, wants_new_destination)  # 接上一行
    from app.core.trip_schedule import _split_cities, day_floor  # 拆城市、算天数下限
    from app.services.transport_switch_service import _SYNTH_PREFIXES  # 代码拼的话不算用户说的
    text = str(content or "").strip()  # 用户原话
    req = dict(state.get("user_requirement") or {})  # 复制一份需求
    # 不在这些步骤、没需求，或者是代码拼的话
    if state.get("current_step") not in _AFTER_DESTINATION or not req or text.startswith(_SYNTH_PREFIXES):
        return None, "", False  # 不处理
    dep = str(req.get("departure_city") or "")  # 出发城市
    # 现在的目的地
    current = _split_cities(str(state.get("selected_destination") or req.get("destination") or ""))
    pending = list((state.get("pending_destination") or {}).get("cities") or [])  # 上一轮问过"加还是换"的城市
    named = [c for c in named_cities(text, dep) if c != dep]  # 这句话提到的城市，不含出发地
    new = [c for c in named if c not in current]  # 新城市
    # 判断是加还是换
    mode = "add" if _hit(text, DEST_ADD_WORDS) else \
        "replace" if _hit(text, DEST_REPLACE_WORDS) or detect_intent(text).wants_back("destination") else ""
    days = int(req.get("travel_days") or 0)  # 现在几天
    if pending:  # 上一轮问过
        asked_days = requested_days(text, days)  # 这句话有没有改天数
        if asked_days is not None and not named:  # 只说了天数，没提城市
            # 问的时候说了\"加进去还得再加天数\"，加天数就是在答这句话；减天数不是。\"改成6天吧\"的\"改成\"说的是天数，不是换目的地。
            # 以前\"多玩2天吧\"被当成没接：石家庄清掉，车票按两座城查，模型却把石家庄写进了行程；\"改成6天吧\"更糟，整趟换成了石家庄
            mode = "add" if asked_days > days else ""
        elif not mode:  # 没说加还是换
            mode = pending_answer(text)  # 看这句是不是回答
    elif mentions_day(text):  # 在说"第几天"
        mode = ""  # 说的是行程，不算要改目的地
    cities = new or (pending if mode else [])  # 要处理哪些城市
    if not cities:  # 一座都没有
        return ({"pending_destination": None}, "", False) if pending else (None, "", False)  # 有待回答的就清掉，否则不处理
    if mode:  # 说清楚了加还是换
        # 算出新的目的地
        target = current + [c for c in cities if c not in current] if mode == "add" else (named if new else pending)
        req["destination"] = "、".join(target)  # 写回需求
        req["city_stays"] = []  # 城市变了，旧的每站天数不再对应，恢复平均分配
        from app.core.state import CLEAR  # 放函数里 import
        from app.tools.rollback_tools import ALL_STEPS, STEP_STATE_FIELDS, _CLEAR_BY_MARK  # 回退工具的清理表
        # 回到目的地步，并清掉待回答
        update: dict = {"user_requirement": req, "current_step": "destination_recommendation", "pending_destination": None}
        for s in ALL_STEPS[ALL_STEPS.index("destination_recommendation"):]:  # 从目的地步往后每一步
            for f in STEP_STATE_FIELDS.get(s, []):  # 这一步的每个字段
                update[f] = CLEAR if f in _CLEAR_BY_MARK else None  # 清掉，旧路线的数据都作废
        # 告诉用户改好了，之前的作废
        return update, (f"好的，目的地改为{'、'.join(target)}。之前按{'、'.join(current)}选好的车次、酒店和行程已经作废，"
                        f"下面先确认目的地，再按新路线重新查交通和住宿。"), False  # 接着说下一步做什么
    if not wants_new_destination(text):          # 只是顺嘴提到（\"上海和石家庄哪个冷\"）
        return ({"pending_destination": None}, "", False) if pending else (None, "", False)  # 有待回答的就清掉，否则不处理
    both = current + new  # 加进去之后的城市
    _, need = day_floor(dep, "、".join(both))  # 算加进去要几天
    # 不够就提醒
    more = f"加进去的话 {len(both)} 座城市至少需要 {need} 天，现在是 {days} 天，还得再加天数。" if need and days < need else ""
    return {"pending_destination": {"cities": new}}, (  # 记下新城市，等用户回答
        # 问用户要加还是换
        f"您现在的行程是去{'、'.join(current)}。想把{'、'.join(new)}加进这次行程（{' → '.join([dep] + both + [dep])}），"
        # 告诉用户怎么回答
        f"还是换成只去{'、'.join(new)}？{more}回复「加进去」或「换成{'、'.join(new)}」就行。"), True



def plan_destination_wish(state: dict, content: str) -> dict | None:  # 还在目的地步：直接改需求里的目的地
    """纯函数：要改就返回要写进状态的内容，不改返回 None"""
    from app.core.intent import DEST_ADD_WORDS, _hit, named_cities, wants_new_destination  # 放函数里 import
    from app.core.trip_schedule import _split_cities  # 拆城市
    from app.services.transport_switch_service import _SYNTH_PREFIXES  # 代码拼的话不算用户说的
    text = str(content or "").strip()  # 用户原话
    req = dict(state.get("user_requirement") or {})  # 复制一份需求
    # 不在目的地步、没需求，或者是代码拼的话
    if state.get("current_step") != "destination_recommendation" or not req or text.startswith(_SYNTH_PREFIXES):
        return None  # 不处理
    if not wants_new_destination(text):  # 没有想换的意思
        return None  # 不处理
    new = named_cities(text, str(req.get("departure_city") or ""))  # 提到的城市
    if not new:  # 一座都没有
        return None  # 不处理
    current = _split_cities(str(req.get("destination") or ""))  # 现在的目的地
    if _hit(text, DEST_ADD_WORDS):  # 说的是加
        new = current + [c for c in new if c not in current]  # 新旧合起来
    if new == current:  # 没变化
        return None  # 不处理
    req["destination"] = "、".join(new)  # 写回需求
    req["city_stays"] = []  # 城市变了，旧的每站天数不再对应，恢复平均分配
    return {"user_requirement": req}  # 只改需求


# 执行改目的地：写状态、返回结果
async def apply_destination_wish(agent: Any, config: dict, state: dict, content: str) -> DestinationResult:
    """Agent 跑之前调：目的地步里换城市，或者过了目的地步以后要加 / 换城市。写失败只记日志，这一轮照常跑"""
    from langchain_core.messages import AIMessage, HumanMessage  # 放函数里 import
    if state.get("current_step") == "destination_recommendation":  # 还在目的地步
        update, note, ask = plan_destination_wish(state, content), "", False  # 走简单的那条
    else:  # 已经过了目的地步
        update, note, ask = plan_destination_change(state, content)  # 走加还是换那条
    if update is None:  # 不用改
        return DestinationResult()  # 返回空结果
    if ask:      # 这一轮不让模型跑：用户这句话和代码问的那句一起记进对话历史，下一轮模型看得到上下文
        # 连同消息一起写进状态
        update = {**update, "messages": [HumanMessage(content=content), AIMessage(content=note)]}
    try:  # 写状态可能失败
        from app.services.state_writer import write_state  # 放函数里 import
        await write_state(agent, config, update)  # 写进状态
    except Exception as exc:  # 写失败了
        app_logger.warning(f"⚠️ 改目的地写状态失败（本轮按原目的地继续）：{exc}")  # 记一条，这一轮按原目的地继续
        return DestinationResult()  # 返回空结果
    old = (state.get("user_requirement") or {}).get("destination")  # 旧目的地
    new = (update.get("user_requirement") or {}).get("destination")  # 新目的地
    if ask:  # 要问用户
        # 记一条
        app_logger.info(f"📍 用户提到新城市 {update['pending_destination']['cities']}，没说加还是换，先问一句（不让模型跑）")
        return DestinationResult(wrote=True, ask=note)  # 把问话交给执行器
    if new is None:  # 只是清掉了待回答
        app_logger.info("📍 上一轮问的\"加还是换\"用户没接，记下的城市清掉")  # 记一条
        return DestinationResult(wrote=True)  # 告诉执行器写过状态
    app_logger.info(f"📍 目的地 {old!r} → {new!r}"  # 记一条
                    # 有没有回到目的地步
                    f"{'（回到目的地步，车次、酒店、行程、预算作废）' if 'current_step' in update else ''}"
                    f"（用户原话：{str(content)[:40]}）")  # 用户原话，排查时看
    return DestinationResult(wrote=True, note=note, entry=True)  # 把结果交回执行器
