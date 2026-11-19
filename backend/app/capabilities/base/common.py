"""几种卡片的 flow 都要用的小函数，放在一起，免得每个包各写一份"""
from typing import Any, Sequence  # 类型提示


async def get_agent_and_state(conversation_id: str) -> tuple[Any, dict, dict]:  # 取 Agent、配置和这个会话当前的状态
    """拿到这个会话的 Agent、config 和当前状态（只读的快照）

    几种 flow 每次读写状态都要这三步（建 agent → 拼 config → 取快照），合成一个函数，调用方一行就够了：
    agent, config, state = await get_agent_and_state(conv_id)
    """
    from app.agents.handoffs.travel_agent import create_travel_agent  # 放函数里 import，免得循环导入
    agent = await create_travel_agent()  # 装配 Agent
    config = {  # 配置
        "configurable": {"thread_id": conversation_id},  # thread_id 就是会话 id，状态按它存
        "recursion_limit": 60,   # LangGraph 默认最多走 25 步，一轮里工具来回调很多次，不够用，调高一点
    }  # 配置写完了
    snap = await agent.aget_state(config)  # 读这个会话的状态
    return agent, config, dict(snap.values or {})  # 三样一起交回去


def duration_to_minutes(text: str) -> int:  # 把"05:30"这种历时换算成分钟
    """历时 HH:mm → 分钟（自动代选时按耗时排序用）

    解析不了就返回一个很大的数，这样这一条按耗时排序时自然排到最后，不会报错，也不会被选中
    """
    try:  # 格式可能不对
        hh, _, mm = str(text or "").partition(":")  # 按冒号切开
        return int(hh) * 60 + int(mm)  # 小时乘 60 再加分钟
    except Exception:  # 格式不对
        return 10 ** 6  # 返回一个很大的数，打分时自然排到最后


def legs_with_dates(state: dict) -> list[tuple[str, str, str]]:  # 把交通段配上查询日期，后面每种卡片都用它
    """按行程顺序算出每一段的 (出发城市, 到达城市, 哪天走)：去程是出发当天，城与城之间是到下一座城的第一天

    高铁、航班、自驾以前各抄了一份一模一样的循环，只是最后装成的类型不一样。
    现在都用这里，各包只负责把结果装成自己的 TrainLeg / FlightLeg / DrivingLeg
    """
    from app.core.trip_schedule import _leg_query_date, _expected_legs  # 放函数里 import
    legs = _expected_legs(state)  # 有哪几段
    out: list[tuple[str, str, str]] = []  # 结果放这
    for index, leg in enumerate(legs):  # 一段段看
        frm, _, to = leg.partition("→")  # 拆出出发地和到达地
        if frm and to:  # 两头都有才算
            out.append((frm, to, _leg_query_date(state, legs, index)))  # 配上这一段该查哪天
    return out  # 交回结果


def leg_signature(legs: Sequence[Any]) -> str:  # 把路线写成字符串，当缓存的键
    """一批段 → 一个字符串，当缓存的 key 用，比如 '北京→天津@2026-10-01|天津→上海@2026-10-02'

    只要求段对象有 from_、to、travel_date 三个属性（高铁、航班、自驾的 Leg 都有），所以不限定具体类型
    """
    # 只要有 from_、to、travel_date 三个属性就行，不管是哪种 Leg 类型
    return "|".join(f"{leg.from_}→{leg.to}@{leg.travel_date}" for leg in legs)