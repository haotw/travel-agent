"""这一轮走哪条通道：先把能确定的定下来，剩下的才请模型判

为什么单独抽一个文件：
1. 分流规则以前散在 chat_contract_service._produce 里，日志看不出"这一轮为什么走了这条路"；
2. 抽成纯函数以后，tests/unit/test_channel_routing.py 可以不连模型、不连数据库地验证顺序。

五条通道（channel）：
- weather：问天气，代码查高德后直出，不经过模型
- direct ：单查一趟车/一班机，代码查 12306/飞常准后直出
- express：勾了"全程交给 AI 自动确认"，一次跑完整份规划
- agent  ：七步状态机，一步一步来
- chat   ：闲聊，模型自由回答

顺序就是优先级，和改动前的线上行为保持一致：
表单/续跑 > 直查 > 天气 > （模型路由）> 快速通道 > 状态机
"""
from dataclasses import dataclass  # dataclass：一个不可变的小结果对象
from typing import Any, Awaitable, Callable, Literal, Optional  # 类型提示

from app.core.intent import detect_intent, UserIntent  # 词表意图：不调模型，毫秒级
from app.services.direct_query import _cities_in  # 认城市（和天气/直查共用一张城市表）

# 通道名。前端/日志/用例都用这几个字符串，别在别处再写一遍字面量
Channel = Literal["weather", "direct", "express", "agent", "chat", "lookup"]


@dataclass(frozen=True)  # frozen：结果建好就不改，测试里可以直接比
class TurnPlan:
    """这一轮的分流结果"""

    channel: Channel  # 走哪条通道
    reason: str  # 为什么走它（进日志和 extra_info，排查时不用再翻代码）


# ===== 天气门禁 =====
# 问天气的"问法"：没有城市时，光说"天气"两个字不算问，得带这些词
_WEATHER_ASK_WORDS = (
    "怎么样", "如何", "会不会", "会下雨", "下雨吗", "下雪吗", "要带伞", "带伞",  # 常见问法
    "穿什么", "冷不冷", "热不热", "多少度", "几度", "适合", "能不能", "要不要",  # 问建议
    "查", "预报", "提醒",  # "查天气""天气预报"
)
# 纯闲聊：没有城市、也没有问法时，只是随口评价天气，不能拿去查
_WEATHER_SMALLTALK = ("不错", "真好", "很好", "挺好", "舒服", "晴朗", "好天气", "天气好", "风和日丽")
# 明确在要行程：这类话里顺带提到天气，也不能被天气通道抢走。
# 不收"几天"：会把"那几天天气怎么样"误判成规划请求
_PLANNING_STRONG = ("规划", "行程", "攻略", "预算", "日游", "自由行", "方案", "安排", "定制", "计划")

# 单项信息查询（lookup）：要有"问"的意思，才认为是在打听信息
_LOOKUP_ASK = ("推荐", "哪家", "哪些", "有什么", "哪里", "介绍", "排行", "怎么选", "值得", "好吃", "好玩", "求", "？", "?", "吗")
# 带这些词是在改行程条件（"酒店太贵了"），不是打听信息 → 交给预处理器/状态机，不进 lookup
_LOOKUP_CHANGE = ("换", "改", "太贵", "便宜点", "好一点", "重新", "不要", "别")


def _hit(text: str, words) -> bool:  # 小工具：这段话里有没有词表里的词
    return any(w in text for w in words)


def looks_like_weather_question(content: str, intent: UserIntent) -> bool:
    """这句话是不是在问天气（而不是随口评价天气、或者在要行程）

    三条同时成立才算：
    1. 提到了天气词（由 detect_intent 判断，单字"冷/热/雨"不算，避免"冷门景点"误判）；
    2. 不是明确的规划请求（"帮我规划杭州三天，顺便看看天气"要交给状态机）；
    3. 有城市，或者有明确的问法/问号。
    另外：没城市又只是"天气不错"这类评价，不算问天气。
    """
    if not intent.weather_object:  # 没提天气词
        return False
    if _hit(content, _PLANNING_STRONG):  # 明确在要行程
        return False
    cities = _cities_in(content)  # 有没有点名城市
    asks = ("?" in content) or ("？" in content) or _hit(content, _WEATHER_ASK_WORDS)  # 有没有问法
    if not cities and not asks:  # 既没城市也没问法：多半是"今天天气不错啊"
        return False
    if not cities and _hit(content, _WEATHER_SMALLTALK):  # 没城市又是评价天气
        return False
    return True


def looks_like_lookup(content: str, intent: UserIntent) -> bool:  # 是不是在打听酒店/美食/景点
    """单项信息查询：问某地有什么酒店/好吃的/好玩的，而不是在做行程、也不是在改条件

    以前这类问题落到闲聊通道，由模型凭记忆答，酒店名和餐厅可能是编的。
    """
    # 只有"强规划词"才否决。「玩」这种弱词出现在信息问题里（"杭州有什么好玩的"）不该把 lookup 挡掉
    if _hit(content, _PLANNING_STRONG) or intent.looks_like_query or intent.weather_object:  # 是规划/查车票/问天气，都不归它
        return False
    if not intent.lookup_object:  # 没提酒店/美食/景点
        return False
    asks = _hit(content, _LOOKUP_ASK)  # 有没有"推荐/哪些/有什么"这类问法
    cities = _cities_in(content)  # 有没有点名城市
    if _hit(content, _LOOKUP_CHANGE) and not asks:  # 在改条件（"酒店太贵了"），不是打听
        return False
    return bool(asks or cities)  # 有问法或有城市才算


# 寒暄/致谢：不用问模型，直接走闲聊（省一次 5–10 秒的路由）
_SMALLTALK_HEADS = ("谢谢你", "谢谢", "多谢", "感谢", "辛苦了", "你好呀", "你好", "您好", "在吗", "哈喽", "hello", "hi", "哈哈", "嗯嗯")


def is_smalltalk(content: str) -> bool:  # 整句只是寒暄/致谢
    """去掉致谢词和句尾语气词后什么都不剩，才算寒暄；"谢谢，那明天呢"不算"""
    text = str(content or "").strip().rstrip("。！!…~～ ").lower()  # 去首尾空白和标点
    if not text or len(text) > 12:  # 太长，多半在说事
        return False
    for head in _SMALLTALK_HEADS:  # 从长到短匹配
        if text.startswith(head):  # 命中开头
            rest = text[len(head):].strip("，,。！!…~～ 呀啊吧呢哦嘛啦呗")  # 去掉剩下的语气词
            return not rest  # 什么都不剩才算纯寒暄
    return False


# 中途（已经在某个步骤里）的短回答，直接算规划的延续，不再问模型
_MIDFLOW_MAX_CHARS = 12


def is_midflow_continuation(content: str, state: Optional[dict], intent: UserIntent) -> bool:  # 是不是中途的延续回答
    """会话已经走到某一步，用户这句又很短/是确认 → 多半在回答流程里的问题

    "高铁吧""2个大人""杭州"这种，状态机上下文已经说明是延续；
    以前每条都要等一次路由（5–10 秒，偶尔超时），这里直接判。
    只在中途生效：需求收集第一步还是交给路由（那时没有上下文）。
    """
    if not state:  # 没有状态（第一句/读不到）
        return False
    step = str(state.get("current_step") or "")  # 现在在哪一步
    if not step or step == "requirement_collection":  # 还在需求收集最前面
        return False
    if intent.is_confirm_reply:  # 确认语（"好的""确认一下"）
        return True
    if state.get("pending_destination"):  # 代码问过"加还是换"，这轮多半在回答
        return True
    return len(str(content or "").strip()) <= _MIDFLOW_MAX_CHARS  # 其余短句


def preliminary_channel(
    content: str, intent: UserIntent, *, has_pending: bool = False,
) -> Optional[TurnPlan]:
    """不调模型就能定下来的通道；定不下来返回 None，交给模型路由

    has_pending：上一轮直查追问过出发地/日期，这轮用户只回了"杭州"——这轮也得走直查
    """
    if intent.looks_like_query or has_pending:  # 单查一趟车/一班机
        return TurnPlan("direct", "单查一趟车/一班机（有交通词 + 查询动词或日期，或上一轮在追问）")
    if looks_like_weather_question(content, intent):  # 问天气
        return TurnPlan("weather", "问天气：代码查高德后直出，不让模型写数字")
    if looks_like_lookup(content, intent):  # 问酒店/美食/景点
        return TurnPlan("lookup", "单项信息查询：代码查网页搜索后带来源直出")
    return None  # 定不下来，交给模型


# 路由函数：默认用带超时和降级的 chat_route_safe；测试里换成桩函数
RouterFn = Callable[..., Awaitable[Any]]


async def plan_turn(
    content: str,
    *,
    history: Optional[list[str]] = None,
    state: Optional[dict] = None,
    form: Optional[dict] = None,
    force_planning: bool = False,
    has_pending: bool = False,
    router: Optional[RouterFn] = None,
    skip_preliminary: bool = False,
) -> TurnPlan:
    """算这一轮走哪条通道（只判断，不执行）

    参数：
    - content：用户这句话
    - history：最近几条对话，给模型路由当上下文
    - state：会话状态摘要（current_step、已确认的选项等），给模型路由当上下文
    - form：前端提交的规划表单；有表单就不用判
    - force_planning：卡片提交后的续跑，直接进状态机
    - has_pending：上一轮直查还在等用户补信息
    - router：路由函数，默认 chat_route_safe；测试里注入桩函数
    - skip_preliminary：直查没接住时的第二次判断，跳过天气/直查门禁，直接问模型
    """
    if force_planning:  # 卡片提交后的续跑
        return TurnPlan("agent", "[续跑] 卡片已提交，强制进状态机")

    if form is not None:  # 前端提交了规划表单：不用判
        if form.get("auto_confirm"):  # 勾了全程交给 AI
            return TurnPlan("express", "[表单] 勾了全程交给 AI 自动确认")
        return TurnPlan("agent", "[表单] 未勾自动确认，逐步确认")

    intent = detect_intent(content)  # 词表意图：毫秒级
    if not skip_preliminary:
        prelim = preliminary_channel(content, intent, has_pending=has_pending)
        if prelim is not None:  # 天气/直查/lookup：不用问模型
            return prelim

    if is_smalltalk(content):  # 寒暄/致谢：直接闲聊，没必要问模型
        return TurnPlan("chat", "寒暄/致谢，直接走闲聊")

    if is_midflow_continuation(content, state, intent):  # 中途的短回答/确认：按规划延续
        return TurnPlan("agent", "会话已在中途，这句是短回答/确认，按规划延续处理（跳过路由）")

    if router is None:  # 没注入就用默认的（带超时和降级）
        from app.agents.routers.chat_router import chat_route_safe  # 放函数里 import，避免模块级循环
        router = chat_route_safe

    result = await router(content, history=history, state=state)  # 问模型：这句话是不是规划
    if result.is_itinerary_planning:
        return TurnPlan("agent", f"路由判为规划：{result.inference_log}")
    return TurnPlan("chat", f"路由判为非规划：{result.inference_log}")
