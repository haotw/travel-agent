"""判断用户这句话要干什么：要不要走规划，前端要显示哪几个技能

用 OpenAI 兼容客户端的 with_structured_output 直接拿到结构化结果，不用自己从文字里抠 JSON。
结果只用在两个地方：1. 判断走不走规划；2. inference_log 进 extra_info 供排查。
（skills 目前不驱动执行，前端状态条用的是状态机的真实步骤，保留只为兼容旧数据和评测。）

chat_route_safe 在外面包了超时和降级：路由只是"选路"，它挂了不该让整轮对话 500。
"""
import asyncio  # asyncio.wait_for：给路由调用加超时

from pydantic import BaseModel, Field  # BaseModel 定义模型要返回的结构；Field 的说明模型也看得到
from app.core.intent import detect_intent  # 词表意图：路由模型不可用时靠它兜底
from app.utils.llm_factory import get_qwen_llm  # 统一读取学校接口地址、模型名和 key
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 技能列表（就是前端 skills 帧能显示的那几种，和规划 Agent 能做的事对应）
SKILL_CATALOG = [
    "search_destination_guide(目的地攻略)", "flight_query(航班查询)",  # 括号前的英文名是技能 id，括号里是给人看的名字
    "train_query(高铁查询)", "hotel_query(酒店住宿)",  # 查高铁和酒店的技能
    "food_recommendation(美食推荐)", "weather_query(天气查询)",  # 美食和天气的技能
    "map_navigation(地图导航)", "itinerary_planning(行程规划)",  # 地图和行程规划的技能
]  # 技能目录写完了

# 路由超时：分类只需要一两百 token，12 秒还没回来就是端点卡住了，按词表降级比让用户干等强。
# 实测这个端点单次 5–10 秒很常见（21 条用例里有 2 条超过 8 秒），8 秒会把正常请求误判成失败。
ROUTER_TIMEOUT_SECONDS = 12.0


class SelectedSkill(BaseModel):  # 模型选中的一个技能
    """前端 skills 帧里的一项（字段名和前端约定好了，不能改）"""
    skill_name: str = Field(description="技能唯一标识，取自技能目录括号前的英文名")  # 技能 id，要和目录里的英文名对上
    title: str = Field(description="技能展示标题，中文")  # 前端状态条上显示的标题
    desc: str = Field(description="一句话说明本轮用该技能做什么，中文")  # 一句话说明这轮用它干嘛


class RouterResult(BaseModel):  # 路由的完整结果，模型必须按这个结构返回
    """意图判断的结果"""
    # description 会被放进提示词里：它是写给模型看的判断规则，不是给人看的注释
    is_itinerary_planning: bool = Field(description="用户是否在请求生成/修改行程规划")
    inference_log: str = Field(description="意图判断的推导过程，中文，供前端展示")  # 判断依据：排错时看模型为什么这么判
    skills: list[SelectedSkill] = Field(description="本轮预计用到的技能，闲聊时为空列表")  # 闲聊时为空列表，前端状态条就不显示


_ROUTER_PROMPT = (  # 路由提示词，拼好放模块级，每次调用都用这一份
    "你是旅行助手的意图路由器。判断用户消息是否为行程规划请求，"  # 第一件事：判断是不是规划
    "并从技能目录中选出本轮预计用到的技能。\n"  # 第二件事：挑出要用的技能
    f"技能目录：{'、'.join(SKILL_CATALOG)}\n"  # 把技能目录塞进提示词
    "## 判断规则\n"
    "1. 闲聊、问候、致谢不算行程规划，技能列表留空；\n"
    "2. 单项查询不算行程规划（is_itinerary_planning=false）：问天气、查一趟车/一班机、"  # 单项查询交给代码通道
    "问某地酒店/美食/景点/怎么走、问某个景点门票——这些由别的通道回答，不要判成规划；\n"
    "3. 正在收集需求/制定行程的对话里的回答（确认、补充信息、选目的地、改某天安排），"  # 中途的短回答要算规划的延续
    "必须视为行程规划的延续（is_itinerary_planning=true），否则用户回一句「确认」流程就断了；\n"
    "4. 用户在要求「帮我规划/安排/改行程」时算规划；只是问信息不算。\n"
)  # 提示词拼完了


def _state_lines(state: dict | None) -> list[str]:  # 把会话状态压成几行给模型看
    """会话状态的简短摘要：当前步骤、需求、已确认项、待确认的城市

    只给判断需要的信息，不要把整个 state（消息列表、行程正文）塞进提示词。
    """
    if not state:  # 没有状态（第一句话，或者读不到 checkpoint）
        return []  # 什么都不加
    lines: list[str] = []  # 结果放这
    step = str(state.get("current_step") or "")  # 状态机现在在哪一步
    if step:  # 有就写上
        lines.append(f"当前步骤：{step}")  # 例如 requirement_collection
    req = state.get("user_requirement") or {}  # 需求
    if req:  # 收过需求
        parts: list[str] = []  # 需求摘要的每一段
        if req.get("departure_city"):  # 出发地
            parts.append(f"{req['departure_city']}出发")  # 例如 北京出发
        parts.append(f"目的地：{req.get('destination') or '未定'}")  # 目的地可能还没定
        if req.get("travel_days"):  # 天数
            parts.append(f"{req['travel_days']}天")  # 例如 4天
        if req.get("departure_date"):  # 出发日期
            parts.append(f"{req['departure_date']} 出发")  # 例如 2026-11-24 出发
        lines.append("需求：" + "，".join(parts))  # 拼成一行
    selected = [  # 已经确认过的选项
        (key, label) for key, label in (
            ("selected_destination", "目的地"), ("selected_transport", "交通"),
            ("selected_hotels", "酒店"), ("selected_food_types", "餐饮"),
            ("itinerary_body", "行程正文"), ("budget", "预算"),
        ) if state.get(key)
    ]  # 列表写完了
    if selected:  # 有确认过的
        lines.append("已确认：" + "、".join(label for _, label in selected))  # 例如 已确认：目的地、交通
    if state.get("pending_destination"):  # 有个新城市还没确认是加还是换
        lines.append("有一个用户刚提到、还没确认「加进路线还是换掉」的新城市")  # 提醒模型这轮多半是在回答这个
    return lines  # 交回摘要


def _prompt_with_context(content: str, history: list[str] | None, state: dict | None) -> str:
    """拼这次路由的提示词：固定规则 + 会话状态 + 最近对话 + 用户这句话"""
    prompt = _ROUTER_PROMPT  # 从固定规则开始
    state_lines = _state_lines(state)  # 状态摘要
    if state_lines:  # 有状态才加
        prompt += "\n## 当前会话状态\n" + "\n".join(f"- {line}" for line in state_lines) + "\n"
    if history:  # 带了历史才拼
        # 带上最近几条对话：这样用户只回一句"确认"，也能看出是在接着做规划
        prompt += "\n\n最近对话记录（供上下文参考）：\n" + "\n".join(history)
    prompt += f"\n\n用户消息：{content}"  # 最后放用户这句话，模型判断的就是它
    return prompt  # 交回拼好的提示词


async def chat_route(  # 问模型这句话要干什么，返回结构化的路由结果
    content: str,  # 用户这句话
    history: list[str] | None = None,  # 最近几轮对话（"role: content"）
    state: dict | None = None,  # 会话状态摘要（current_step、需求、已确认项）
) -> RouterResult:  # 强类型结果
    """判断意图，顺便挑出要显示的技能

    history：最近几轮对话（用户和助手都有），用户只回"确认"这种短话时，靠它接上前面的需求收集。
    以前只看这一条消息，需求收集到一半就被当成闲聊了。
    state：会话状态，用来判断"这句话是不是在回答流程里的问题"（比如在交通步说"高铁吧"）。
    """
    prompt = _prompt_with_context(content, history, state)  # 拼提示词

    llm = get_qwen_llm(streaming=False, temperature=0)  # 分类要稳；必须读取学校的 base_url
    # 这一行做了四件事：把 schema 放进提示词 → 让模型按函数调用的格式返回 → 自动检查 → 变成 RouterResult
    structured = llm.with_structured_output(RouterResult, method="function_calling")
    result = await structured.ainvoke(prompt)  # 调模型，等结构化结果回来
    # 记下判断结果，排查走错路时看这条
    app_logger.info(f"路由结果: planning={result.is_itinerary_planning}, skills={[s.skill_name for s in result.skills]}")
    return result  # 把路由结果交回去


def _history_suggests_continuation(content: str, history: list[str] | None) -> bool:  # 看历史像不像在回答流程里的问题
    """最近一条助手消息在提问、用户这句又很短 → 多半是在回答需求收集的问题

    降级时没有模型可问，只能靠这个：用户只回"杭州"「2个大人」，如果上一条助手在问
    "请问您想去哪里旅游？"，那这句话就是规划的延续，不是闲聊。
    """
    last = next((h for h in reversed(history or []) if h.startswith("assistant:")), "")  # 最近一条助手消息
    if not last:  # 没有历史
        return False  # 判断不了
    body = last.split(":", 1)[-1].strip()  # 去掉 "assistant:" 前缀
    asks = body.endswith(("？", "?")) or any(w in body for w in ("请问", "告诉我", "您想", "要不要", "需要我"))  # 在提问
    return asks and len(content.strip()) <= 30  # 又在提问、回答又很短


def fallback_router_result(
    content: str, state: dict | None = None, history: list[str] | None = None,
) -> RouterResult:  # 路由模型不可用时的兜底
    """用词表、当前步骤和历史上下文兜底：宁可判成规划（多跑一步状态机），也别把用户的话丢给闲聊

    判据（命中任一就算规划）：
    - 这句话像在做行程（planning_noise：规划/行程/攻略/玩/预算…）；
    - 会话已经不在需求收集步 → 当成规划的延续；
    - 提到了"第几天"（在改某一天的安排）；
    - 上一条助手在提问，用户这句很短（在回答需求收集的问题）。
    """
    from app.core.intent import mentions_day  # 放函数里 import，和 detect_intent 同一个词表层

    intent = detect_intent(content)  # 词表意图
    step = str((state or {}).get("current_step") or "requirement_collection")  # 现在在哪一步
    planning = bool(  # 四条判据任一命中
        intent.planning_noise  # 像在做行程
        or step != "requirement_collection"  # 已经在流程里
        or mentions_day(content)  # 在改第几天
        or _history_suggests_continuation(content, history)  # 在回答流程里的提问
    )
    return RouterResult(  # 造一个和模型同结构的结果
        is_itinerary_planning=planning,  # 走不走规划
        inference_log=("[降级] 路由模型不可用，按词表、当前步骤和历史判断："
                       f"{'像行程请求' if intent.planning_noise else '无行程词'}，"
                       f"当前步骤 {step}，"
                       f"{'在回答流程里的提问' if _history_suggests_continuation(content, history) else '无待答问题'}"),  # 说明依据
        skills=[],  # 降级时不猜技能
    )  # 结果写完了


async def chat_route_safe(  # 带超时和降级的路由：外部只用这个
    content: str,
    history: list[str] | None = None,
    state: dict | None = None,
) -> RouterResult:
    """路由失败（超时、接口报错、结构化输出失败）时按词表降级，不把异常抛给整轮对话"""
    try:  # 路由可能超时或报错
        return await asyncio.wait_for(  # 给整个路由调用加超时
            chat_route(content, history=history, state=state),
            timeout=ROUTER_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:  # 端点卡住了
        app_logger.warning(f"⚠️ 意图路由超时（{ROUTER_TIMEOUT_SECONDS:g}s），按词表和上下文降级判断")  # 记一条
    except Exception as exc:  # 接口报错、结构化输出失败等
        app_logger.warning(f"⚠️ 意图路由失败，按词表和上下文降级判断：{type(exc).__name__}: {exc}")  # 记一条
    return fallback_router_result(content, state, history)  # 降级结果
