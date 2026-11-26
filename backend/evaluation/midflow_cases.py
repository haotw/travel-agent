"""中途（会话已经在某个步骤里）的用例：验证 V3 的"短回答跳过路由"

和 router_cases 的区别：这里每条都带会话状态，因为 V3 的判据依赖 current_step。
只用于通道评测和 bench，不参与 planning 评测（那边不传状态）。
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class MidflowCase:
    """一条中途用例：这句话 + 当前状态 → 期望通道"""

    msg: str  # 用户这句话
    state: dict = field(default_factory=dict)  # 会话状态摘要
    channel: str = ""  # 期望通道
    note: str = ""  # 用例说明


MIDFLOW_CASES: list[MidflowCase] = [
    MidflowCase("高铁吧", {"current_step": "transport_planning"}, "agent", "中途选交通方式（短回答）"),
    MidflowCase("飞机吧", {"current_step": "accommodation_planning"}, "agent", "中途裸方式词（短回答）"),
    MidflowCase("好的", {"current_step": "accommodation_planning"}, "agent", "中途确认（短回答）"),
    MidflowCase("谢谢你", {"current_step": "itinerary_generation"}, "chat", "中途致谢（寒暄直判）"),
    MidflowCase("帮我看看这个行程安排合理吗", {"current_step": "itinerary_generation"}, "agent", "中途长问句（仍走路由）"),
    MidflowCase(
        "那几天天气怎么样",
        {"current_step": "accommodation_planning", "selected_destination": "杭州",
         "user_requirement": {"departure_date": "2026-12-01", "travel_days": 4}},
        "weather", "中途问天气（带状态补城市）",
    ),
    MidflowCase("杭州有什么好吃的", {"current_step": "accommodation_planning"}, "lookup", "中途问美食"),
]
