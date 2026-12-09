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
    history: list[str] = field(default_factory=list)  # 最近对话（线上格式 "role: content"）


MIDFLOW_CASES: list[MidflowCase] = [
    # ===== ① 中途短回答 / 确认：跳过路由 =====
    MidflowCase("高铁吧", {"current_step": "transport_planning"}, "agent", "中途选交通方式（短回答）"),
    MidflowCase("飞机吧", {"current_step": "accommodation_planning"}, "agent", "中途裸方式词（短回答）"),
    MidflowCase("好的", {"current_step": "accommodation_planning"}, "agent", "中途确认（短回答）"),
    MidflowCase("谢谢你", {"current_step": "itinerary_generation"}, "chat", "中途致谢（寒暄直判）"),
    MidflowCase("帮我看看这个行程安排合理吗", {"current_step": "itinerary_generation"}, "agent", "中途长问句（仍走路由）"),
    # ===== ② 中途问天气 / 单项查询 =====
    MidflowCase(
        "那几天天气怎么样",
        {"current_step": "accommodation_planning", "selected_destination": "杭州",
         "user_requirement": {"departure_date": "2026-12-01", "travel_days": 4}},
        "weather", "中途问天气（带状态补城市）",
    ),
    MidflowCase("杭州有什么好吃的", {"current_step": "accommodation_planning"}, "lookup", "中途问美食"),

    # ===== ③ 其它步骤的短回答：目的地 / 餐饮 / 预算 / 交通 =====
    MidflowCase("上海", {"current_step": "destination_recommendation"}, "agent", "目的地步只回城市名"),
    MidflowCase("特色小吃", {"current_step": "food_planning"}, "agent", "餐饮步选类型"),
    MidflowCase("人均5000", {"current_step": "budget_summarization"}, "agent", "预算步改预算"),
    MidflowCase("都可以", {"current_step": "transport_planning"}, "agent", "交通步不挑（不在确认词表里）"),
    MidflowCase("那就第二个吧", {"current_step": "destination_recommendation"}, "agent", "选第二个（不算纯确认）"),
    MidflowCase("好的就这样吧", {"current_step": "budget_summarization"}, "agent", "确认语 + 句尾语气词"),

    # ===== ④ 中途的长句：必须回到路由，不能被「短回答」规则吃掉 =====
    MidflowCase("把第四天改成博物馆", {"current_step": "itinerary_generation"}, "agent", "行程步改某一天"),
    MidflowCase("我想去成都了", {"current_step": "itinerary_generation"}, "agent", "行程步临时加城市"),

    # ===== ⑤ 中途问天气 / 酒店：门禁在状态里补城市 =====
    MidflowCase("杭州天气怎么样", {"current_step": "accommodation_planning"}, "weather", "中途问天气（城市在话里）"),
    MidflowCase("推荐个酒店", {"current_step": "accommodation_planning"}, "lookup", "中途问酒店（城市靠状态）"),

    # ===== ⑥ 代码问过「加还是换」，用户这句是回答 =====
    MidflowCase(
        "加进去吧",
        {"current_step": "accommodation_planning", "pending_destination": {"cities": ["石家庄"]}},
        "agent", "回答「加还是换」（有待定城市）",
    ),

    # ===== ⑦ 需求收集第一步：短回答也不能被中途规则接管 =====
    MidflowCase(
        "杭州",
        {"current_step": "requirement_collection"},
        "agent", "需求第一步的短回答（仍走路由）",
        history=["assistant: 请问您想去哪里旅游？"],
    ),

    # ===== ⑧ 中途改需求：都留在规划通道（怎么改由代码写状态） =====
    MidflowCase("换成飞机吧", {"current_step": "accommodation_planning"}, "agent", "中途换交通方式"),
    MidflowCase("改成5天", {"current_step": "budget_summarization"}, "agent", "中途改天数"),
    MidflowCase("也想去苏州", {"current_step": "accommodation_planning"}, "agent", "中途加城市"),
    MidflowCase("酒店便宜点", {"current_step": "accommodation_planning"}, "agent", "中途改住宿条件（不能被 lookup 抢走）"),

    # ===== ⑨ 混合输入：拼音确认 =====
    MidflowCase("queren（确认）", {"current_step": "accommodation_planning"}, "agent", "拼音 + 括号中文的确认语"),
]
