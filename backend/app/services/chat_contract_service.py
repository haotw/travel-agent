"""一轮对话从头到尾的总调度：存消息 → 判断意图 → 选一条路跑（直查 / 快速通道 / 状态机）→ 生成行程清单 → 存回复

所有要发给前端的东西都变成事件，推进同一个事件流里，接口层再把它们写成 SSE 发出去
"""
import asyncio  # asyncio：Python 的异步框架，协程、锁、任务都在这
import weakref  # weakref：弱引用，没人用了就能被回收
from sqlalchemy import select  # select 拼查询语句
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型

from app.core.events import (  # 从 app.core.events 导入下面这些
    make_event, ROLE_DONE, ROLE_ERROR, ROLE_ITINERARY,
    ROLE_ASSISTANT,  # ROLE_ASSISTANT 回复帧
    ROLE_SKILL_UI,  # ROLE_SKILL_UI 卡片帧
)  # 导入写完了
from app.core.event_stream import EventStream  # 事件流
from app.core.intent import detect_intent  # 词表意图：判断勾没勾自动确认
from app.core.turn_trace import TurnTrace  # 节点级耗时
from app.services.chat_stream_executor import execute_turn  # execute_turn：跑一轮：规划类的消息交给 Agent
from app.services.direct_query import has_pending_ticket_query, try_direct_ticket_query  # 直查通道；has_pending 判断上一轮是否还在追问
from app.services.turn_plan import TurnPlan, plan_turn  # 分流：这一轮走哪条通道（纯函数，可单测）
from app.services.lookup_query import try_lookup_query  # 单项信息查询：酒店/美食/景点，代码查网页搜索
from app.services.weather_reply import try_weather_query  # 天气：代码查高德后直出，不让模型写数字
from app.services.itinerary_plan_service import generate_plan, latest_plan_id  # generate_plan：把行程整理成清单存进数据库
from app.services.chat_compress_service import compress_content, COMPRESS_THRESHOLD  # compress_content：压缩长文为摘要
from app.services.conversation_service import get_owned_conversation  # 查会话并核对归属
from app.models.message import Message  # 消息表
from app.utils.logger import app_logger  # 全项目共用的日志对象
def _hit_auto_confirm(content: str) -> bool:  # 定义函数 _hit_auto_confirm：收 content，返回 bool
    """表单里有没有勾“全程交给 AI 自动确认”"""
    return detect_intent(content).auto_confirm  # 把 detect_intent 的结果里的 auto_confirm 交回给调用方


async def _load_router_state(conversation_id: str) -> dict | None:  # 给路由读一份会话状态
    """读这个会话现在的 checkpoint 状态，给路由当上下文（读不到就返回 None）

    路由以前只看最近四条文本，不知道用户已经走到哪一步、选了什么。
    现在把 current_step、需求、已确认项一起给它，判断"这句话是不是在回答流程里的问题"才准。
    """
    try:  # 读状态可能失败（新会话、库抖动），失败了不影响分流
        from app.agents.handoffs.travel_agent import create_travel_agent  # 放函数里 import，避免循环导入
        agent = await create_travel_agent()  # 装配 Agent（状态存在 checkpointer 里）
        snap = await agent.aget_state({"configurable": {"thread_id": conversation_id}})  # 读快照
        values = dict(snap.values or {})  # 转成普通字典
        return values or None  # 新会话是空的，返回 None
    except Exception:  # 读不到
        app_logger.warning("读取会话状态失败，本轮路由不带状态", exc_info=True)  # 记一条，继续跑
        return None  # 当成没有状态


class _SkillUiRecorder:  # 定义类 _SkillUiRecorder
    """套在事件流外面，顺手记下这一轮推过的卡片

    卡片只在这一轮的事件里出现，用户刷新页面或者切回这个会话，卡片就没了。
    这里不改推送，只是记一下最近那张卡片，这一轮结束时存进回复消息的 extra_info["skill_ui"]，
    前端拉历史消息时就能把卡片原样画回来
    """

    def __init__(self, inner: EventStream) -> None:  # 构造方法：建对象时跑一次，收 inner
        """inner：真正往前端推的那条事件流"""
        self._inner = inner  # 把 inner 存到 self._inner
        self.skill_ui: dict | None = None  # 最近一张卡片 {skill_name, data}

    def push(self, event: dict) -> None:  # 定义方法 push：收 event，不返回值
        """是卡片帧就记一下，然后原样往下推"""
        try:  # 清单失败不能拖累整轮回复，单独兜着
            # 这几个条件都满足就走这里
            if event.get("role") == ROLE_SKILL_UI and isinstance(event.get("content"), dict):
                # 只记下来，照常往下推
                self.skill_ui = event["content"]
        except Exception:  # 清单生成失败走这里
            pass  # 这里出错不要紧，直接忽略
        self._inner.push(event)  # 往事件流推 event

    def close(self) -> None:  # 定义方法 close：不用传参，不返回值
        """收尾交给里面那条流"""
        self._inner.close()  # 关掉 self._inner

    # push、close、async for 都和 EventStream 一样用，下游不用知道外面套了一层
    def __aiter__(self):
        return self._inner.__aiter__()  # 调 self._inner.__aiter__，把结果返回

async def get_latest_skill_ui_message(db: AsyncSession, conversation_id, skill_name: str) -> Message | None:
    """找到会话里最近一张指定类型的卡片。"""
    query = (select(Message)
             .where(Message.conversation_id == conversation_id, Message.role == "assistant",
                    Message.extra_info["skill_ui"]["skill_name"].as_string() == skill_name)
             .order_by(Message.created_at.desc(), Message.id.desc())
             .limit(1))
    return (await db.execute(query)).scalar_one_or_none()


async def mark_skill_ui_submitted(  # 定义异步函数 mark_skill_ui_submitted：收 db、conversation_id、skill_name、payload，不返回值
    db: AsyncSession, conversation_id, skill_name: str, payload,  # 参数 db、conversation_id、skill_name、payload
) -> None:  # 参数写完了，返回 None
    """用户提交卡片后，把"已经提交了、每段选的是哪个"记到那张卡片所在的消息里

    不记的话，用户切走再切回来，卡片按历史重新画出来又是没选过、还能点的样子。
    这里找到最近一条带同一种卡片的回复消息，把选中的结果写进 extra_info["skill_ui"]["submitted"]，
    前端看到它就把卡片画成已提交、不能再点。只影响显示，出错了只记日志，不影响提交本身
    """
    try:  # 清单失败不能拖累整轮回复，单独兜着
        raw = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)  # 按条件二选一，存到 raw
        selections: dict[str, str] = {}  # selections 设成空字典
        for seg in raw.get("segments") or []:  # 挨个遍历 raw 里的 segments（没有就用 空列表），每次拿到 seg
            sid = seg.get("segment_id")  # seg 里的 segment_id，存到 sid
            picked = seg.get("option_id") or seg.get("hotel_id") or seg.get("brand_id")  # seg 里的 option_id，存到 picked
            if sid and picked:  # sid 有值 并且 picked 有值就走这里
                selections[str(sid)] = str(picked)  # picked 转成字符串，存到 selections[sid 转成字符串]
        msg = await get_latest_skill_ui_message(db, conversation_id, skill_name)
        if msg is not None:
            extra = msg.extra_info
            frame = {**extra["skill_ui"], "submitted": {"selections": selections}}
            msg.extra_info = {**extra, "skill_ui": frame}
            await db.commit()
    except Exception:  # 清单生成失败走这里
        app_logger.exception("卡片提交态落库失败（仅影响历史回放，不影响主流程）")  # 打错误日志，连堆栈一起记：卡片提交态落库失败仅影响历史回放


# 正在后台跑的对话任务。事件循环只弱引用任务，自己不留一份的话，任务可能跑到一半就被回收了
_TURN_TASKS: set[asyncio.Task] = set()

# 同一个会话同一时间只跑一轮，后来的排队。不排队的话，连点两次发送、或者卡片被双击提交，
# 两轮会同时改同一个会话的状态，后写的把先写的盖掉。锁放在弱引用字典里，没人用了自动回收
_CONV_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def conversation_lock(conversation_id: str) -> asyncio.Lock:  # 定义函数 conversation_lock：收 conversation_id，返回 asyncio.Lock
    """取这个会话的锁，没有就新建一把（卡片提交接口改状态前也要拿这把锁）"""
    lock = _CONV_LOCKS.get(conversation_id)  # _CONV_LOCKS 里的 conversation_id，存到 lock
    if lock is None:  # lock 是 None 就走这里
        lock = _CONV_LOCKS[conversation_id] = asyncio.Lock()  # 建一把异步锁，存到 lock、_CONV_LOCKS[conversation_id]
    return lock  # 把 lock 交回给调用方


async def _run_in_order(conversation_id: str, start) -> None:  # 定义异步函数 _run_in_order：收 conversation_id、start，不返回值
    """拿到锁再跑。start 是一个返回协程的函数：拿到锁才创建协程，排队时被取消也不会留下一个没跑的协程"""
    async with conversation_lock(conversation_id):  # 同一个会话要排队：拿到这把锁才能跑
        await start()  # 拿到锁才创建协程，排队时被取消也不会留下没跑的协程


async def run_chat_turn(  # 定义异步函数 run_chat_turn：收 db、user_id、conversation_id 等 8 个参数，返回 EventStream
        db: AsyncSession, user_id: str, conversation_id: str, content: str,  # 参数 db、user_id、conversation_id、content
        force_planning: bool = False, persist_user: bool = True,  # 参数 force_planning、persist_user
        resume_stage: str | None = None, form: dict | None = None,  # 参数 resume_stage、form
) -> EventStream:  # 参数写完了，返回 EventStream
    """跑一轮对话：马上返回事件流，真正的活在后台任务里干（调用方要在请求结束前把事件流读完）

    下面三个参数是给卡片提交用的（用户在卡片上选完提交后，要接着往下跑一轮）：
    - force_planning：直接走状态机，不用再判断意图
    - persist_user：不存用户消息（这一轮的"用户消息"是代码拼的，用户没说过这句话，不该出现在聊天记录里）
    - resume_stage：提交后状态机走到了哪一步，开头那句"正在为您……"按它来写，免得说的和实际不一样
    """
    stream = EventStream()  # 先建好事件流，马上就能还给接口
    # 放到后台任务里跑，这样可以边跑边往前端推。
    # 任务对象自己要存一份：被回收的话这一轮就断了，前端永远等不到 done
    task = asyncio.create_task(_run_in_order(conversation_id, lambda: _produce(
        db, user_id, conversation_id, content, stream,  # 这一行放：db、user_id、conversation_id、content
        force_planning=force_planning, persist_user=persist_user,  # 参数：force_planning、persist_user
        resume_stage=resume_stage, form=form,  # 参数：resume_stage、form
    )))  # 后台任务建好了
    _TURN_TASKS.add(task)  # 自己留一份引用，防止任务跑到一半被回收
    task.add_done_callback(_TURN_TASKS.discard)  # 任务结束时把引用删掉，不会越攒越多
    return stream  # 立刻把流还给接口，接口马上能开始读

# 卡片提交以后接着跑的那一轮，开头先说的那句话，按状态机现在在哪一步来挑
_RESUME_PENDING_TEXT = {
    "accommodation_planning": "\U0001F684 车次已确认，正在为您规划住宿…\n",  # 键 accommodation_planning：「🚄 车次已确认，正在为您规划…」
    "food_planning": "住宿已确认，正在为您安排餐饮…\n",  # 键 food_planning：「住宿已确认，正在为您安排餐饮…」
    "itinerary_generation": "住宿已确认，正在为您生成行程报告…\n",  # 键 itinerary_generation：「住宿已确认，正在为您生成行程…」
    "budget_summarization": "行程已生成，正在为您汇总预算…\n",  # 键 budget_summarization：「行程已生成，正在为您汇总预算…」
}  # 字典写完了

async def _produce(  # 定义异步函数 _produce：收 db、user_id、conversation_id 等 9 个参数，不返回值
        # 参数 db、user_id、conversation_id、content、stream
        db: AsyncSession, user_id: str, conversation_id: str, content: str, stream: EventStream,
        force_planning: bool = False, persist_user: bool = True,  # 参数 force_planning、persist_user
        resume_stage: str | None = None, form: dict | None = None,  # 参数 resume_stage、form
) -> None:  # 参数写完了，返回 None
    """一轮对话真正干活的地方（跑在后台任务里），按下面 1–12 的顺序走；出了错推 error 和 done，最后一定关流"""
    import time  # 只在这里用：记一轮的端到端耗时
    from app.core.metrics import CHANNEL_LATENCY, CHANNEL_TURNS  # 分流指标

    started = time.perf_counter()  # 这一轮开始的时间
    channel = "unknown"  # 还没分流前先记 unknown
    outcome = "ok"  # 这一轮成没成
    trace = TurnTrace()  # 节点级耗时
    try:  # 清单失败不能拖累整轮回复，单独兜着
        stream = _SkillUiRecorder(stream)  # 外面套一层，顺手记下这一轮推过的卡片
        # 1. 第一条消息拿来当会话标题
        conv = await get_owned_conversation(db, conversation_id, user_id)
        if conv and conv.title == "新对话" and persist_user:  # 还是默认标题，而且这轮要存用户消息
            conv.title = content[:30]  # 用这句话的前 30 个字当会话标题
            await db.commit()  # 标题改了，先提交

        # 2. 存用户消息
        if persist_user:
            db.add(Message(conversation_id=conversation_id, role="user", content=content))  # 把用户这句话写进消息表
            await db.commit()  # 提交，消息才算真的存下

        # 3. 最近 4 条消息给意图判断当上下文
        hist_q = select(Message.role, Message.content).where(
            Message.conversation_id == conversation_id  # 只查这个会话的
        ).order_by(Message.created_at.desc()).limit(4)  # 按时间倒序取最新 4 条，判断"杭州"这种短回答要靠它
        hist_rows = (await db.execute(hist_q)).all()  # 执行查询，把这几条都取出来
        history = [f"{r.role}: {r.content}" for r in reversed(hist_rows)]  # 倒回时间正序，拼成 role: content 给路由用

        # 4. 先做确定性分流，再请模型判：
        #    表单/续跑不用判；天气和单查车票由代码直接答；剩下的才问模型"这是不是规划"。
        #    规则本身在 services/turn_plan.py，这里只负责执行，日志里会打 [channel]。
        _auto_quick_hit = bool(form.get("auto_confirm")) if form else _hit_auto_confirm(content)
        if _auto_quick_hit:  # 勾了"全程交给 AI"
            stream.push(make_event(ROLE_ASSISTANT, "✈️ 正在为您规划行程，请稍候…\n"))  # 先回一句，让用户知道开始了

        # 读一次会话状态给路由当上下文（第一句话没有状态可读；读不到也不影响分流）
        _t = time.perf_counter()  # 路由 + 读状态一起记
        router_state = None
        if not force_planning and form is None and len(hist_rows) > 1:
            router_state = await _load_router_state(conversation_id)

        plan = await plan_turn(  # 这一轮走哪条通道
            content, history=history, state=router_state, form=form,  # 这句话、历史、状态、表单
            force_planning=force_planning,  # 卡片续跑
            has_pending=has_pending_ticket_query(conversation_id),  # 上一轮直查还在等用户补信息
        )  # 分流写完了
        trace.record("route", (time.perf_counter() - _t) * 1000)  # 分流耗时
        app_logger.info(f"[channel] {plan.channel} ← {plan.reason}")  # 这一轮为什么走这条路
        channel = plan.channel  # 记下来给指标用

        # 5. 直查/天气：代码答完就结束，不进状态机
        resolved_text = None  # 代码已经答好的文字（直查/天气）
        if plan.channel == "direct":  # 单查一趟车/一班机
            _t = time.perf_counter()
            resolved_text = await try_direct_ticket_query(content, stream, conversation_id)  # 代码查 + 代码拼表
            trace.record("direct", (time.perf_counter() - _t) * 1000)
            if resolved_text is None:  # 直查没接住（工具缺失、表格拼不出来）：退回按路由判
                plan = await plan_turn(  # 跳过天气/直查门禁，直接问模型
                    content, history=history, state=router_state, form=form,
                    force_planning=force_planning, has_pending=False, skip_preliminary=True,
                )
                app_logger.info(f"[channel] {plan.channel} ← 直查未接住，改由 {plan.reason}")
        if resolved_text is None and plan.channel == "weather":  # 问天气
            _t = time.perf_counter()
            resolved_text = await try_weather_query(  # 代码查高德，带上会话状态补城市/日期窗口
                content, stream, intent=detect_intent(content), state=router_state,
            )
            trace.record("weather", (time.perf_counter() - _t) * 1000)
            app_logger.info("[weather] 天气由代码直查通道回答，不进状态机")

        if resolved_text is None and plan.channel == "lookup":  # 问酒店/美食/景点
            _t = time.perf_counter()
            resolved_text = await try_lookup_query(content, stream, state=router_state)  # 代码查网页搜索，带来源直出
            trace.record("lookup", (time.perf_counter() - _t) * 1000)
            app_logger.info("[lookup] 单项信息查询由代码直出，不进状态机")

        # 6. 要做规划的话，先回一句"正在规划"，让用户知道在跑
        if resolved_text is None and plan.channel == "agent" and not _auto_quick_hit:
            _resume_text = _RESUME_PENDING_TEXT.get(resume_stage or "")  # 看这次续跑有没有专门的提示语
            stream.push(make_event(ROLE_ASSISTANT, _resume_text or (  # 先推一句等待提示，用户不用对着空白干等
                "\U0001F684 车次已确认，正在为您规划住宿…\n" if force_planning  # 卡片续跑时的提示语
                else "\u2708\ufe0f 正在为您规划行程，请稍候…\n"  # 普通规划的提示语
            )))  # 后台任务建好了

        # 7. 勾了"全程交给 AI"的，看能不能走快速通道（普通规划消息在这里判定；表单已经判过，这里补建 express_req）
        express_req = None
        express_sync = None  # 快速通道要回写状态机的数据，默认没有
        if resolved_text is None and plan.channel in ("agent", "express") and not force_planning:
            from app.services.express_planning_service import try_express_planning  # 放在函数里 import，避免循环导入
            express_req = await try_express_planning(user_id, content, stream, form=form)  # 能走快速通道就返回需求，否则返回 None
            if express_req is None and plan.channel == "express":  # 表单说要走，但条件复核没过
                plan = TurnPlan("agent", "快速通道条件复核未通过，回落状态机")  # 回落
                app_logger.info(f"[channel] {plan.channel} ← {plan.reason}")  # 记一条
            elif express_req is not None and plan.channel != "express":  # 普通消息命中快速通道
                plan = TurnPlan("express", "勾了自动确认，走快速通道")  # 换成快速通道
                app_logger.info(f"[channel] {plan.channel} ← {plan.reason}")  # 记一条

        planning = plan.channel in ("agent", "express")  # 这一轮算不算规划（后面压缩、出清单都看它）

        # 8. 执行：代码已答 / 快速通道 / 状态机（或闲聊）
        if resolved_text is not None:  # 直查或天气已经答完
            full_text, state_step, itinerary_ready, body = resolved_text, None, False, None  # 不动状态机，也不出行程
        elif plan.channel == "express":  # 能走快速通道
            from app.services.express_planning_service import run_express_planning  # run_express_planning：快速通道主流程：查数据 → 挑选 → 生成行程 → 算预算，返回
            _t = time.perf_counter()
            full_text, body, express_sync = await run_express_planning(express_req, stream)  # 一次请求做完整份规划
            trace.record("express", (time.perf_counter() - _t) * 1000)
            if full_text is None:  # 快速通道半路放弃（返回 None）
                app_logger.info("[express] 极速模式未接管，回落状态机")  # 记一条日志：express 极速模式未接管
                # 这一轮实际是状态机跑的，状态已经由它写好了。以前这里不清掉，后面的 sync_express_state 照样执行，
                # 把状态改成"预算步 + 空行程 + 快速通道提取的需求"，状态机这一轮的结果被整份盖掉
                express_req = None
                _t = time.perf_counter()
                full_text, state_step, itinerary_ready, body = await execute_turn(  # 交回状态机，照常跑一轮
                    # 传 user_id、conversation_id，参数 form
                    user_id, conversation_id, content, True, stream, form=form, trace=trace
                )  # execute_turn 的参数写完了
                trace.record("agent", (time.perf_counter() - _t) * 1000)
            else:  # 快速通道成功了
                # 快速通道一次就把行程做完了，和状态机里"交了新行程"是一回事
                state_step, itinerary_ready = "budget_summarization", True
        else:  # 状态机（agent）或闲聊（chat）
            # 多城天数不够的提醒不在这里加了：以前只认表单、用户打字说的认不出；而且这时还不知道这一轮
            # 会停在哪一步。现在由执行器在目的地步按状态算（chat_stream_executor 后处理 3）
            _t = time.perf_counter()
            full_text, state_step, itinerary_ready, body = await execute_turn(
                # 传 user_id、conversation_id，参数 form
                user_id, conversation_id, content, planning, stream, form=form, trace=trace
            )  # execute_turn 的参数写完了
            trace.record("agent", (time.perf_counter() - _t) * 1000)

        # 9. 行程清单
        # 只有这一轮交了新行程才重新生成：full_text 就是代码刚拼好的行程全文，body 是逐日结构。
        # 以前预算步每一轮都重新生成，用户只是问一句"清单在哪"，也拿模型那句短回复去提炼清单，
        # 清单标题会变成那句话，还白白多调一次 DeepSeek 和一堆高德接口
        plan_id = None
        if planning and itinerary_ready and body:  # 这轮刚交完行程，要生成清单
            stream.push(make_event(ROLE_ITINERARY, {  # 先告诉前端：清单生成中
                "status": "pending", "id": "", "message": "行程清单生成中...",  # 这一行放：状态、id、message
            }))  # stream.push 的参数写完了
            try:  # 清单失败不能拖累整轮回复，单独兜着
                # 整理成清单存库，拿到清单 id
                _t = time.perf_counter()
                plan_id = await generate_plan(db, conversation_id, full_text or "", structure=body)
                trace.record("plan_card", (time.perf_counter() - _t) * 1000)
                stream.push(make_event(ROLE_ITINERARY, {  # 告诉前端生成好了，带上 id
                    # 这一行放：状态、id、message
                    "status": "success", "id": plan_id, "message": "行程清单已生成，点击查看！",
                }))  # stream.push 的参数写完了
            except Exception:  # 清单生成失败走这里
                app_logger.exception("行程清单生成失败")  # 打错误日志，连堆栈一起记：行程清单生成失败
                stream.push(make_event(ROLE_ITINERARY, {  # 告诉前端失败了，回复照常发
                    "status": "error", "id": "", "message": "行程清单生成失败",  # 这一行放：状态、id、message
                }))  # stream.push 的参数写完了
        elif planning and state_step == "budget_summarization":  # 已经在预算步，比如只是改了预算
            # 行程没变，就不重新生成了，把上一版清单的按钮再挂一次。
            # 预算步的提示词会让模型说"点对话下方的「查看行程清单」"，按钮得一直在最下面
            plan_id = await latest_plan_id(db, conversation_id)
            if plan_id:  # 查到了才推
                stream.push(make_event(ROLE_ITINERARY, {  # 再告诉前端一次，页面上的入口才不会丢
                    # 这一行放：状态、id、message
                    "status": "success", "id": plan_id, "message": "行程清单已生成，点击查看！",
                }))  # stream.push 的参数写完了

        # 10. 快速通道跑完，把结果写进状态机，用户后面再改需求就能接着在状态机里聊。
        # 这一步和清单生成成没成功无关：清单失败也要写，不然状态里还是上一轮的旧目的地
        if express_req is not None:
            try:  # 回写失败也不影响已经发出去的回复
                from app.services.express_planning_service import sync_express_state  # sync_express_state：快速通道跑完以后，把结果一次性写进这个会话的状态机
                await sync_express_state(  # 把结果写回状态机，用户后面才能接着改
                    conversation_id, express_req, full_text or "", plan_id, express_sync  # 这一行放：conversation_id、express_req
                )  # sync_express_state 的参数写完了
            except Exception:  # 回写失败走这里
                app_logger.exception("[express] 状态机短期记忆同步失败（不影响本轮回复）")  # 只记日志，不打断这一轮
        # 11. 推 done：前端到这里就结束等待，后面存库慢一点也不拖用户
        stream.push(make_event(ROLE_DONE, "finish", code=200))

        # 12. 存回复。太长的话另存一份压缩版给列表预览用，全文放在 extra_info["original"]
        saved_text = full_text
        if planning and len(full_text) > COMPRESS_THRESHOLD:  # 规划类长文太长
            saved_text = await compress_content(full_text)  # 压缩成摘要再存，省后面几轮的上下文
        extra: dict = {
            "original": full_text,  # 全文
            "inference_steps": plan.reason,  # 这一轮为什么走这条通道（路由依据也在里面）
            "channel": plan.channel,  # 通道：direct/weather/express/agent/chat（指标和排查都用它）
            "trace": trace.as_list(),  # 节点级耗时（路由/通道/模型/工具/清单）
        }  # 全文和判断依据放进 extra_info，排错和回放都用得上
        if stream.skill_ui:  # 这轮推过卡片
            extra["skill_ui"] = stream.skill_ui  # 存下来，刷新页面还能把卡片画回来
        if plan_id:  # 这轮有清单
            # 存下清单入口，拉历史时还能点开
            extra["itinerary_plans"] = {"status": "success", "id": plan_id, "message": "行程清单已生成，点击查看！"}
        db.add(Message(  # 把回复写进消息表
            conversation_id=conversation_id,  # 会话 id，直接用变量 conversation_id
            role="assistant",  # 参数 role 传 「assistant」
            content=saved_text,  # 存压缩后的文字
            extra_info=extra,  # 全文和卡片都在这
        ))  # db.add 的参数写完了
        await db.commit()  # 提交，这一轮的回复落库
    except Exception as e:  # 中途任何一步出错都走这里
        outcome = "error"  # 指标记一笔失败
        app_logger.exception("对话服务异常")  # 完整堆栈进日志
        stream.push(make_event(ROLE_ERROR, str(e)))  # 告诉前端出错了
        stream.push(make_event(ROLE_DONE, "finish", code=500))  # 再推一帧 done(500)，前端才知道这轮结束了
    finally:  # 不管成没成功都要收尾
        CHANNEL_TURNS.labels(channel, outcome).inc()  # 这一轮走了哪条通道、成没成
        CHANNEL_LATENCY.labels(channel).observe(time.perf_counter() - started)  # 端到端耗时
        app_logger.info(f"[trace] {trace.summary()}")  # 最慢的几个节点，排查时先看这行
        stream.close()  # 不关流，接口的 async for 就永远等不到头
