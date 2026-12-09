"""判断用户这句话要不要走规划（通道已经在 services/turn_plan 里定好了）

为什么不用 with_structured_output：实测这个网关的 function calling 路径单次 8–12 秒，
同样提示词纯文本只要 1.7 秒。路由只输出一个布尔，没必要走结构化调用——
改成"只回一行 PLAN 或 CHAT"，代码解析，解析不了就按词表降级。

RouterResult.skills 保留字段只为兼容旧数据和评测；现在不产生技能预测
（前端状态条用的是状态机的真实步骤，不需要路由预言）。

chat_route_safe 在外面包了超时和降级：路由只是"选路"，它挂了不该让整轮对话 500。
"""
import asyncio  # asyncio.wait_for：给路由调用加超时
import json  # 兼容模型偶尔输出 JSON 的情况
import time  # 熔断计时用单调时钟
import weakref  # 每个事件循环一个信号量：测试里反复 asyncio.run 也不会串

from pydantic import BaseModel, Field  # BaseModel 定义模型返回的结构
from app.config import settings  # 超时/闸门/熔断阈值都从配置读，端点抖动能调
from app.core.intent import detect_intent  # 词表意图：路由模型不可用时靠它兜底
from app.core.metrics import ROUTER_DEGRADED  # 降级次数（timeout/gate/circuit/error）
from app.utils.llm_factory import get_qwen_llm  # 统一读取学校接口地址、模型名和 key
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 路由超时：分类只需要几十个 token，超过这个时间就按词表降级（默认 3 秒，来自 ROUTER_TIMEOUT_S）
ROUTER_TIMEOUT_SECONDS = float(settings.router_timeout_s)
# 并发闸门：同时最多这么多个路由请求，抢名额最多等这么久，抢不到直接降级（不排队）
_ROUTER_GATE_WAIT_SECONDS = 0.2
_GATES: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # 事件循环 → 信号量


def _gate() -> asyncio.Semaphore:
    """当前事件循环的信号量（懒创建：测试里每次 asyncio.run 都是新循环）"""
    loop = asyncio.get_running_loop()
    sem = _GATES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(int(settings.router_gate))
        _GATES[loop] = sem
    return sem


# ===== 熔断：连续失败就打开，打开期间直接降级；到期只放一个探针 =====
# state：closed 正常 / open 全降级 / half_open 只允许一个探针在飞
_BREAKER = {"state": "closed", "fail_streak": 0, "open_until": 0.0, "probe": False}


def _breaker_allow() -> bool:
    """能不能真的去调端点：True=放行；False=这一轮直接按规则降级"""
    b = _BREAKER
    if b["state"] == "closed":
        return True
    if b["state"] == "open" and time.monotonic() >= b["open_until"]:
        if not b["probe"]:  # 到期后第一个请求当探针
            b["probe"] = True
            b["state"] = "half_open"
            return True
        return False
    if b["state"] == "half_open" and not b["probe"]:  # 探针被中止了，补一个
        b["probe"] = True
        return True
    return False


def _breaker_record(ok: bool) -> None:
    """记一次真实调用的结果：成功关闭熔断；失败累计，到次数就打开"""
    b = _BREAKER
    if ok:
        b.update(state="closed", fail_streak=0, open_until=0.0, probe=False)
        return
    b["probe"] = False
    b["fail_streak"] += 1
    if b["state"] == "half_open" or b["fail_streak"] >= int(settings.router_fails_to_open):
        b["state"] = "open"
        b["open_until"] = time.monotonic() + float(settings.router_open_seconds)


def _breaker_release_probe() -> None:
    """探针没打成（比如被闸门挡了）：放掉探针名额，让下一个请求去试"""
    _BREAKER["probe"] = False


class SelectedSkill(BaseModel):  # 保留结构：旧数据和评测还在反序列化它
    """（已不再产生）前端 skills 帧里的一项"""
    skill_name: str = Field(description="技能唯一标识")  # 技能 id
    title: str = Field(description="技能展示标题，中文")  # 展示标题
    desc: str = Field(description="一句话说明")  # 说明


class RouterResult(BaseModel):  # 路由的完整结果
    """意图判断的结果"""
    is_itinerary_planning: bool = Field(description="用户是否在请求生成/修改行程规划")
    inference_log: str = Field(description="意图判断的依据，中文，供排查")  # 判断依据
    skills: list[SelectedSkill] = Field(default_factory=list, description="（已废弃，恒为空）")  # 兼容旧数据


_ROUTER_PROMPT = (  # 路由提示词：短、只输出一行
    "你是旅行助手的意图路由器。只输出一行：PLAN 或 CHAT，竖线后跟不超过 20 字的理由。\n"
    "PLAN：用户在要求生成/修改行程，或正在回答需求收集里的问题（确认、补充信息、选目的地、改某天）。\n"
    "用户只是陈述出行计划（如「明天坐高铁去上海旅游」）也算 PLAN：他往往省略「帮我规划」。\n"
    "CHAT：闲聊、问候、致谢；或者只是问一句信息（天气、车票、酒店、美食、景点、怎么走、门票）。\n"
    "输出示例：PLAN|用户在确认目的地\n"
)  # 提示词拼完了

# 历史消息给路由只看最近两条、每条最多 200 字：分类不需要整段行程正文
_HISTORY_ITEMS = 2
_HISTORY_CHARS = 200

# 用户消息最多给路由看这么多字：粘一整段攻略进来时，中间部分对"要不要规划"没用，
# 还拖慢提示词。留头留尾，结尾那句诉求不会丢
_ROUTER_MAX_CHARS = 1200


def _clip(text: str) -> str:
    """超过上限就留头留尾，中间用省略号代替"""
    s = str(text or "")
    if len(s) <= _ROUTER_MAX_CHARS:
        return s
    half = _ROUTER_MAX_CHARS // 2
    return s[:half] + "\n……（中间省略）……\n" + s[-half:]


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
        # 只留最近两条、每条最多 200 字：分类不需要整段行程正文（实测长历史对延迟影响不大，但没必要塞）
        recent = [" ".join(str(h).split())[:_HISTORY_CHARS] for h in history[-_HISTORY_ITEMS:]]
        prompt += "\n\n最近对话记录（供上下文参考）：\n" + "\n".join(recent)
    prompt += f"\n\n用户消息：{_clip(content)}"  # 最后放用户这句话，模型判断的就是它（超长只留头尾）
    return prompt  # 交回拼好的提示词


def _parse_router_reply(text: str) -> tuple[bool | None, str]:  # 解析"PLAN|理由"这种一行回复
    """返回 (是否规划, 理由)；认不出返回 (None, "")，由调用方降级

    模型偶尔会加反引号、句号，或者干脆回 JSON；这里都兼容一下。
    """
    raw = str(text or "").strip()  # 原样
    if not raw:  # 空回复
        return None, ""
    first = raw.splitlines()[0].strip().strip("`'\" ")  # 只取第一行，去掉反引号
    head, _, reason = first.partition("|")  # 竖线前是判定，后面是理由
    head = head.strip().strip("：:,.。；; ").upper()  # 去掉标点
    reason = reason.strip()
    if head.startswith("PLAN") or head.startswith("规划") or head == "是":  # 判成规划
        return True, reason or head
    if head.startswith("CHAT") or head.startswith("闲聊") or head in ("否", "不是", "NO"):  # 判成闲聊
        return False, reason or head
    try:  # 兼容模型直接回 JSON
        data = json.loads(raw)
        if isinstance(data, dict) and "is_itinerary_planning" in data:
            return bool(data["is_itinerary_planning"]), str(data.get("inference_log") or "")
    except Exception:  # 不是 JSON
        pass
    return None, ""  # 认不出


async def chat_route(  # 问模型这句话要不要走规划
    content: str,  # 用户这句话
    history: list[str] | None = None,  # 最近几轮对话（"role: content"）
    state: dict | None = None,  # 会话状态摘要（current_step、需求、已确认项）
) -> RouterResult:  # 强类型结果
    """判断要不要规划：一条纯文本调用，只输出 PLAN/CHAT 一行

    history：最近几轮对话，用户只回"确认"这种短话时，靠它接上前面的需求收集。
    state：会话状态，用来判断"这句话是不是在回答流程里的问题"（比如在交通步说"高铁吧"）。
    """
    prompt = _prompt_with_context(content, history, state)  # 拼提示词

    # max_tokens 给小值：路由只输出几十个 token；纯文本调用在这个网关上约 2 秒，
    # 而结构化（function calling）要 8–12 秒，这是这次提速的关键
    # max_retries=0：分类失败就走规则，重试只会把 3 秒变 6 秒
    llm = get_qwen_llm(streaming=False, temperature=0, max_tokens=48, max_retries=0)
    response = await llm.ainvoke(prompt)  # 调模型，等一行文字
    planning, reason = _parse_router_reply(str(getattr(response, "content", "") or ""))  # 解析
    if planning is None:  # 输出不合规
        app_logger.warning(f"⚠️ 路由输出无法解析，按词表降级：{str(getattr(response, 'content', ''))[:80]}")
        return fallback_router_result(content, state, history)  # 用词表/历史兜底
    result = RouterResult(  # 造结果
        is_itinerary_planning=planning,  # 走不走规划
        inference_log=reason or ("模型判为规划" if planning else "模型判为非规划"),  # 判断依据
        skills=[],  # 不再产生技能预测
    )
    app_logger.info(f"路由结果: planning={planning}（{result.inference_log[:30]}）")  # 记一条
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


async def chat_route_safe(  # 带超时、并发闸门、熔断和降级的路由：外部只用这个
    content: str,
    history: list[str] | None = None,
    state: dict | None = None,
) -> RouterResult:
    """路由失败（超时、报错、闸门满、熔断打开）时按词表降级，不把异常抛给整轮对话

    顺序：熔断判定 → 抢并发名额 → 真的调端点（带超时）→ 记结果
    - 熔断打开：0ms 降级，不再碰端点；
    - 闸门满：最多等 0.2 秒，抢不到就降级（排队只会让延迟不可控）；
    - 超时/报错：计一次失败，连续几次就打开熔断。
    """
    if not _breaker_allow():  # 熔断打开（或半开时已有人在探）
        ROUTER_DEGRADED.labels("circuit").inc()
        app_logger.info("[router] 熔断打开，直接按词表降级")
        return fallback_router_result(content, state, history)

    gate = _gate()  # 闸门在 wait_for 外面：排队时间不能算进调用超时
    try:
        await asyncio.wait_for(gate.acquire(), timeout=_ROUTER_GATE_WAIT_SECONDS)
    except asyncio.TimeoutError:  # 同时在飞的请求太多
        _breaker_release_probe()  # 探针没打成，把名额让回去
        ROUTER_DEGRADED.labels("gate").inc()
        app_logger.warning(f"⚠️ 路由排队超过 {_ROUTER_GATE_WAIT_SECONDS:g}s，直接按词表降级")
        return fallback_router_result(content, state, history)

    try:  # 路由可能超时或报错
        result = await asyncio.wait_for(  # 给整个路由调用加超时
            chat_route(content, history=history, state=state),
            timeout=ROUTER_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:  # 端点卡住了
        _breaker_record(False)
        ROUTER_DEGRADED.labels("timeout").inc()
        app_logger.warning(f"⚠️ 意图路由超时（{ROUTER_TIMEOUT_SECONDS:g}s），按词表和上下文降级判断")  # 记一条
    except Exception as exc:  # 接口报错等
        _breaker_record(False)
        ROUTER_DEGRADED.labels("error").inc()
        app_logger.warning(f"⚠️ 意图路由失败，按词表和上下文降级判断：{type(exc).__name__}: {exc}")  # 记一条
    else:  # 正常返回
        _breaker_record(True)
        return result
    finally:
        gate.release()  # 不管成没成都要还名额

    return fallback_router_result(content, state, history)  # 降级结果
