"""一轮对话怎么跑：规划类的消息交给 Agent，跑完再做后处理；闲聊直接问模型

同目录下几个文件是从这里拆出去的，各管一件事：
- direct_query.py     直查通道（单独问一趟车、一班飞机，不进状态机）
- weather_reply.py    查天气；目的地推荐那一步的天气
- destination_reply.py 目的地推荐那一步的回复怎么拼（天数提醒、天气放进各城介绍、结尾问句）
- reply_cleaning.py   清理模型回复里漏出来的协议标记和工具痕迹
- itinerary_render.py 用代码把行程和预算表拼成文字

规划类的消息都是"先写完再发"：Agent 跑完一整轮 → 只取模型最后一次说的话 → 做后处理（换成卡片说明、
补天气、换成代码拼的行程）→ 最后再分小段发给前端。发出去的就是最终的样子，不用边发边改
"""

import re
import time  # time.perf_counter：节点级 trace 用

from langchain_core.messages import HumanMessage  # 把用户这句话包成模型认的消息

from app.core.events import make_event, ROLE_ASSISTANT, ROLE_SKILLS  # 回复帧和真实步骤状态帧
from app.core.intent import detect_intent  # 词表意图：判断问天气、问车票
from app.core.event_stream import EventStream  # 事件流，执行器往里推帧
from app.agents.handoffs.travel_agent import create_travel_agent, get_llm  # 装配好的 Agent 和模型客户端
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.core.metrics import DESTINATION_INTRO, REPLY_CLEANED, WEATHER_BLOCK  # 三个计数器，用数字看这些规则还有没有用
# 代码拼行程正文、按字速发送
from app.services.itinerary_render import _INVITE_TAIL, _push_rendered, _render_itinerary_body
from app.services.reply_cleaning import _scrub_leak_text, _strip_model_weather  # 清理模型回复里漏出来的东西
from app.services.direct_query import _query_fallback_text, try_direct_ticket_query  # 单查一趟车的直查通道
from app.services.weather_reply import _weather_blocks, try_weather_query  # 天气由代码查，不让模型写
from app.services.turn_plan import looks_like_weather_question  # 和分流用同一个天气门禁，闲聊不误判
from app.services.destination_reply import compose_destination_reply, missing_city_sections  # 拼目的地回复，看每座城有没有介绍


_STEP_STATUS = {
    "requirement_collection": ("requirement_collection", "需求整理", "读取并校验本次出行需求"),
    "destination_recommendation": ("search_destination_guide", "目的地推荐", "结合需求确定目的地与游玩顺序"),
    "accommodation_planning": ("hotel_query", "酒店住宿", "查询各站住宿候选"),
    "itinerary_generation": ("itinerary_planning", "行程规划", "生成已确认交通与住宿对应的逐日行程"),
    "budget_summarization": ("budget_summary", "预算核算", "核对本次行程费用"),
}
_TRANSPORT_STATUS = {
    "train": ("train_query", "高铁查询", "查询各行程段的真实车次与余票"),
    "flight": ("flight_query", "航班查询", "查询各行程段的真实航班与票价"),
    "driving": ("map_navigation", "自驾路线", "查询各行程段的驾车路线"),
}


def _status_for_step(step: str | None, values: dict | None = None) -> dict | None:
    """把状态机真实步骤翻成前端状态条；不使用意图路由器预测的未来技能。"""
    if not step:
        return None
    if step == "transport_planning":
        requirement = (values or {}).get("user_requirement") or {}
        selected = set(requirement.get("transport_types") or [])
        # 交通后处理按 train → flight → driving 依次选择实际执行分支，这里与它保持一致。
        mode = next((name for name in ("train", "flight", "driving") if name in selected), "train")
        skill_name, title, desc = _TRANSPORT_STATUS[mode]
    else:
        status = _STEP_STATUS.get(step)
        if status is None:
            return None
        skill_name, title, desc = status
    return {"skill_name": skill_name, "title": title, "desc": desc}


def _push_step_status(stream: EventStream, step: str | None, values: dict | None = None) -> None:
    """只发送此刻真正执行的一步；同一轮推进后可再次调用以更新状态。"""
    status = _status_for_step(step, values)
    if status:
        stream.push(make_event(ROLE_SKILLS, status))

async def _stream_plain(content: str, stream: EventStream) -> str:  # 闲聊走这里：模型边生成边推，用户看着字一个个出来
    """闲聊：直接问模型，边生成边发，不走规划 Agent"""
    chunks: list[str] = []  # 攒下所有片段，最后要存库
    async for chunk in get_llm().astream([HumanMessage(content=content)]):  # 流式调模型，一小段一小段地收
        if chunk.content:  # 有的片段是空的，跳过
            chunks.append(chunk.content)  # 先攒着
            stream.push(make_event(ROLE_ASSISTANT, chunk.content))  # 马上推给前端
    return "".join(chunks)  # 把全文交回去，存库用


def _scrub(raw: str) -> str:  # 清理模型回复里的协议标记和工具痕迹
    """清理一次，顺便把删掉了多少字记进日志

    想知道这几条清理规则到底还有没有用，看指标 routemind_reply_cleaned_total{rule="protocol_leak"}：
    一直是 0，说明模型已经不往正文里漏协议标记了，规则可以删
    """
    out = _scrub_leak_text(raw)  # 真正的清理规则在 reply_cleaning 里
    if out != raw:  # 清掉过东西
        app_logger.warning(f"🧽 清掉模型回复里的协议标记/工具痕迹 {len(raw) - len(out)} 字")  # 记下清了多少字
        REPLY_CLEANED.labels("protocol_leak").inc()  # 指标加 1，长期为 0 就说明这条规则可以删了
    return out  # 交回干净的文字


async def _collect_reply(agent, input_data: dict, config: dict, trace=None) -> str:  # 跑完一整轮 Agent，只取最后一段正式回答
    """跑完一整轮 Agent，返回要给用户看的那段话（先不发给前端，等后处理完再一起发）

    一轮里模型往往会被调用好几次：调工具 → 拿到结果 → 再调工具 → …… → 最后一次才是正式回答。
    中间那几次说的多是"我来查一下"，或者把上一次的话换个说法再说一遍，所以只取最后一次有文字的那段。
    trace 给了就顺手记每次模型调用和每个工具的耗时（节点级 trace）。
    """
    replies: list[str] = []      # 每次模型调用说的话（原文，用到哪段才清理哪段）
    buf: list[str] = []          # 这一次调用目前收到的字
    starts: dict[str, tuple[str, float]] = {}  # run_id → (节点名, 开始时间)
    async for event in agent.astream_events(input_data, config=config, version="v2"):  # 监听 Agent 这一轮的所有事件
        etype = event.get("event")  # 这个事件是什么类型
        run_id = event.get("run_id")  # 这次调用的 id
        if etype in ("on_chat_model_start", "on_tool_start"):  # 开始：记下起点
            name = "model" if etype == "on_chat_model_start" else f"tool:{event.get('name') or 'unknown'}"
            starts[run_id] = (name, time.perf_counter())
        elif etype in ("on_chat_model_end", "on_tool_end"):  # 结束：记一段耗时
            item = starts.pop(run_id, None)
            if item is not None and trace is not None:
                trace.record(item[0], (time.perf_counter() - item[1]) * 1000)
        # 工具节点里如果有工具自己调模型（以前的知识库检索会改写问题、给结果排序；现在已经删了），
        # 那些字也会冒出来。按节点名跳过工具节点里的模型输出，那不是说给用户听的。现在没有这样的工具，留着当护栏
        if (event.get("metadata") or {}).get("langgraph_node") == "tools":
            continue  # 工具内部调模型的文字不算回复，跳过
        if etype == "on_chat_model_stream":  # 模型正在吐字
            content = getattr(event.get("data", {}).get("chunk"), "content", None)  # 取这一小段文字，取不到就是 None
            if content:  # 有内容才要
                buf.append(content)  # 先攒进这次调用的缓冲区
        elif etype == "on_chat_model_end":  # 模型这次调用结束了
            replies.append("".join(buf))  # 把这次说的话拼好存起来
            buf.clear()  # 清空缓冲区，下次调用重新攒
    if buf:                       # 最后一次没收到结束事件的话，剩下的字也算一次
        replies.append("".join(buf))  # 也算作一次调用的回复
    # 记下调了几次、每次多少字，排查"模型没说话"时看
    app_logger.info(f"🧩 本轮模型调用 {len(replies)} 次，各次字数：{[len(r) for r in replies]}")
    # 从最后一次往前找，清理完还有字的那一段就是回复。结果和"每段都清理一遍再取最后一段"一样，
    # 但中间那几段用户看不到，不再清理、不再计数：以前它们也记进 routemind_reply_cleaned_total，
    # 指标偏高，判断"这条规则还有没有用"时会被误导
    for raw in reversed(replies):
        text = _scrub(raw).strip() if raw.strip() else ""  # 清理后还有字才算；空的直接当没有
        if text and re.search(r"[\u4e00-\u9fffA-Za-z0-9]", text):  # 只有标点不算正式回答
            return text  # 从后往前第一段有字的，就是正式回答
    return ""  # 每段都是空的，这一轮模型没说话


def _zero_leg_guard(vals: dict) -> tuple[bool, str]:  # 判断是不是本地游玩：出发地就是目的地，0 段交通
    """是不是本地游玩（出发城市就是目的地，一段城际交通都没有）

    返回 (是不是, 出发城市)。出发城市或目的地没填，或者有城际交通，返回 (False, 出发城市)
    """
    from app.core.trip_schedule import _split_cities, _expected_legs  # 放函数里 import，避免循环导入
    dep = str(((vals.get("user_requirement") or {}).get("departure_city")) or "").strip()  # 取出发城市，一路防 None
    if not dep or not _split_cities(vals.get("selected_destination") or ""):  # 出发地或目的地没定
        return False, dep  # 还判断不了，先当不是
    return (not _expected_legs(vals)), dep  # 有几段交通只看 _expected_legs


# submit_itinerary_body_tool 提交成功时，返回的话里有这几个字（"✅ 已接收 3 天行程结构"）。
# 看到它就说明这一轮交了新行程，要用代码把行程和预算表拼出来
_BODY_READY_MARK = "天行程结构"


_ACCOMMODATION_STEP = "accommodation_planning"  # 住宿步的名字，写成常量防写错

_TRANSPORT_STEP = "transport_planning"  # 交通步的名字

# 交通卡片三种方式各自的固定说法：(自动代选成功时的开头, 代选没选全时的说明, 卡片一班都没查到时的说明, 可以改成哪两种)
_CARD_TEXTS = {
    "train": ("已按「耗时 + 价格 + 出发时段」为您选定各段高铁",  # 高铁：自动选定时的开头、有缺段时、查不到时、可切换的说法
              "有行程段暂时没有可自动选定的高铁班次（12306 未返回结果或已无余票）",  # 有段没选上时说的话
              # 全部查不到时说的话，以及能改成什么
              "实时高铁班次暂时查询不到（12306 数据源本次未返回余票）", "「改航班」/「改自驾」"),
    "flight": ("已按「票价 + 飞行时间 + 出发时段」为您选定各段航班",  # 航班的四句话
               "有航段暂时没有查到可自动选定的航班（航班数据源未返回结果）",  # 有段没选上
               "实时航班暂时查询不到（航班数据源本次未返回结果）", "「改高铁」/「改自驾」"),  # 全部查不到，以及能改成什么
    "driving": ("已按高德默认策略为您确认各段自驾路线",  # 自驾的四句话
                "有自驾路段暂时没有查到路线（高德数据源未返回结果）",  # 有段没查到
                # 全部查不到，以及能改成什么
                "实时自驾路线暂时查询不到（高德数据源本次未返回结果）", "「改高铁」/「改航班」"),
}  # 四句话的表写完了


# 目的地步的后处理：删模型写的天气，再放代码查的天气
async def _finish_destination_reply(text: str, vals: dict, turn_step: str | None, content: str) -> str:
    """目的地步的后处理：查天气、算天数，交给 destination_reply 拼成最终回复"""
    from app.core.trip_schedule import _split_cities, day_floor, day_shortage_text  # 放函数里 import，避免循环导入
    req = vals.get("user_requirement") or {}  # 取需求
    # 优先用选定的目的地，没选就用需求里的
    cities = _split_cities(str(vals.get("selected_destination") or req.get("destination") or ""))
    followup = turn_step == "destination_recommendation"  # 还在目的地步说明是追问轮，不是第一次进来

    stripped = _strip_model_weather(text)  # 删掉模型自己写的天气句子
    if stripped != text:  # 真的删到了
        app_logger.warning("⚠️ 已剔除模型自写的天气句子/占位语（改由代码渲染）")  # 记一条
        REPLY_CLEANED.labels("model_weather").inc()  # 指标加 1

    # 天数提醒：只在进入这一步那一轮写（追问轮再写一遍就成了每句话都在催）
    note = ""
    days = int(req.get("travel_days") or 0)  # 取天数
    play, need = day_floor(str(req.get("departure_city") or ""), "、".join(cities))  # 算这些城市的天数下限
    if need and days < need and not followup:  # 天数不够，而且是第一次进来才提醒
        note = day_shortage_text(len(play), need, days)  # 生成提醒语，放到回复开头
        # 记一条
        app_logger.info(f"📏 多城天数不够：{play} 至少 {need} 天，当前 {days} 天，已在回复开头提醒")

    # 多城、手动确认、进入轮：每座城都该有一段 `### 城市` 介绍。缺了只记下来（代码没法替模型写介绍），
    # 看指标 routemind_destination_intro_total{result="missing"} 有没有在涨
    if len(cities) > 1 and not followup and not vals.get("auto_confirm"):
        missing = missing_city_sections(stripped, cities)  # 查哪座城模型没写介绍
        DESTINATION_INTRO.labels("missing" if missing else "complete").inc()  # 记指标，看模型漏写得多不多
        if missing:  # 有漏写的
            # 只记日志，代码不替模型编介绍
            app_logger.warning(f"⚠️ 目的地步回复缺少城市介绍：{missing}（模型这一轮没写，代码不补写）")

    asks_weather = bool(detect_intent(content).weather_object)  # 这句话有没有问天气
    blocks: list[tuple[str, str]] = []  # 天气块，默认没有
    if followup and not asks_weather and stripped.strip():  # 追问轮又没问天气，模型也说了话
        # 不用再加天气，第一次进来已经写过
        app_logger.info(f"⏭️ 目的地步追问轮、没问天气：不追加天气块（{cities} 已在进入轮渲染过）")
    else:  # 否则要带天气
        blocks = await _weather_blocks(cities, str(req.get("departure_date") or ""), days)  # 代码查高德，拿到每座城的天气块
        # 记指标，分进入轮和追问轮
        WEATHER_BLOCK.labels("followup" if followup else "entry", "rendered" if blocks else "empty").inc()
        if blocks:  # 查到了
            # 记一条
            app_logger.info(f"✅ 天气已由代码渲染（{[c for c, _ in blocks]} / 行程 {days} 天，放进各城介绍）")
        else:  # 没查到
            app_logger.warning(f"⚠️ 代码渲染天气为空（城市={cities}，不追加、不编造）")  # 只记日志，宁可不写也不编

    out = compose_destination_reply(stripped, blocks, note)  # 把介绍、天气块、提醒语拼成回复
    if not out.strip():  # 拼完还是空的
        # 给一句固定说明，不让用户对着空白
        out = "实时天气暂时没有查到，为避免给您不准确的信息，这里先不写具体气温，建议出发前再看一下当地天气预报。"
        # 记一条
        app_logger.warning("⚠️ 目的地步回复为空（模型只写了天气、天气又没查到），改用固定说明")
    return out  # 交回目的地回复


async def execute_turn(  # 跑一轮的入口：总调度调的就是它
        # 用户、会话、这句话、要不要规划、事件流
        user_id: str, conversation_id: str, content: str, planning: bool, stream: EventStream,
        form: dict | None = None,  # 规划表单，没有就是 None
        trace=None,  # 节点级耗时（调用方传 TurnTrace，不传就不记）
) -> tuple[str, str | None, bool, list | None]:  # 返回正文、当前步骤、行程好没好、行程结构
    """跑一轮：规划类的消息交给 Agent，闲聊直接问模型

    返回 (回复全文, 状态机现在在哪一步, 这一轮有没有交新行程, 逐日行程)：
    - 第三项为 True 时，上一层会重新生成"行程清单"
    - 逐日行程是状态里的 itinerary_body，生成清单时用
    - 闲聊不进状态机，后三项是 None / False / None
    """
    if planning:  # 规划类走 Agent，闲聊走最下面
        agent = await create_travel_agent()  # 装配 Agent
        # 只有表单轮才写 trip_form：没带就不动状态里的旧值。
        # 以前每轮都写 None，会把它冲掉——模型第一轮没来得及调 record_requirement_tool 时，
        # 表单里的日期就丢了，之后怎么问都补不回来
        input_data = {"messages": [HumanMessage(content=content)], "user_id": user_id}
        if form is not None:
            input_data["trip_form"] = form
        # 一轮里工具会来回调很多次，LangGraph 默认的 25 步上限不够用
        config = {"configurable": {"thread_id": conversation_id}, "recursion_limit": 60}
        try:  # 先读这一轮开始前的状态
            pre_snap = await agent.aget_state(config)  # 读这个会话现在的状态
            # 新会话还没有 current_step，中间件会当成需求收集步，这里也一样看
            turn_step = (pre_snap.values or {}).get("current_step") or "requirement_collection"
        except Exception:  # 读不到也不能崩
            from types import SimpleNamespace
            pre_snap = SimpleNamespace(values={})
            turn_step = None  # 当成不知道在哪一步

        # 完整结构化表单代表开始一份新规划，不是对旧行程的自然语言局部修改。
        # 即使前端复用了旧 conversation id，也要先清掉旧 checkpoint，否则旧的预算/行程步骤会把表单
        # 误送进“酒店重选”“改天数”等预处理器。
        form_submission = form is not None
        if form_submission and (pre_snap.values or {}):
            from app.services.replan_service import reset_for_form_submission
            await reset_for_form_submission(agent, config, pre_snap.values or {})
            pre_snap = await agent.aget_state(config)
            turn_step = "requirement_collection"

        # 目的地步里用户点名换城市：先由代码把需求里的目的地改好（天气、天数下限、提示词都按它），
        # 放在改天数前面："想去石家庄，改成 3 天"要按新目的地算天数下限
        from app.services.destination_wish_service import DestinationResult, apply_destination_wish
        # 先处理换目的地：Agent 跑之前由代码改状态
        _dest = await apply_destination_wish(agent, config, pre_snap.values or {}, content) \
            if turn_step and not form_submission else DestinationResult()
        if _dest.wrote:  # 状态改过了
            pre_snap = await agent.aget_state(config)  # 重新取快照，免得后面拿旧数据盖回去
        if _dest.ask:  # 说不清是加还是换
            # 过了目的地步以后用户提到新城市、没说加还是换：代码问一句就结束这一轮，不让模型跑。
            # 以前模型会让用户"从头来"，或者把原来的行程原样再交一遍
            await _push_rendered(stream, _dest.ask)
            return _dest.ask, turn_step, False, None  # 这一轮到此结束，模型不跑

        # 用户说要改天数：先由代码改好状态（过了交通步的回到交通步重新查），再让 Agent 跑。
        # 写了状态就重新取一次快照，免得下面改交通方式时拿旧的需求把新天数盖回去
        from app.services.days_change_service import apply_days_change
        # 再处理改天数，要按新目的地算下限
        _days_note, _days_changed = await apply_days_change(agent, config, pre_snap.values or {}, content) \
            if turn_step and not form_submission else ("", False)
        if _days_changed:  # 天数改过了
            pre_snap = await agent.aget_state(config)  # 重新取快照

        # 不论本轮开始时在交通、住宿、行程还是预算步骤，都先解析“改航班/酒店便宜点”等重选条件。
        # 条件、回退步骤、旧结果清理在一次状态更新中完成，避免 Agent 先回退后仍读取旧表单。
        from app.services.replan_service import apply_replan_request
        _replan = await apply_replan_request(
            agent, config, pre_snap.values or {}, content, form_submission=form_submission,
        ) if turn_step else None
        _replan_note = _replan.note if _replan and _replan.wrote else ""
        _switch_note = _replan_note if _replan and _replan.transport_mode else ""
        _replan_req = None
        _replan_accommodation_prefs = None
        if _replan and _replan.wrote:
            pre_snap = await agent.aget_state(config)
            turn_step = _replan.target_step or turn_step
            _replan_req = dict((pre_snap.values or {}).get("user_requirement") or {})
            _replan_accommodation_prefs = (pre_snap.values or {}).get("accommodation_search_preferences")

        if _replan and getattr(_replan, "ask", ""):  # 像是在问要不要换交通：反问一句就结束，不改状态
            await _push_rendered(stream, _replan.ask)  # 按字速推给前端
            return _replan.ask, turn_step, False, None  # 这一轮到此结束，模型不跑

        # 到这里表单重置、改天数和重选条件都已经落库，turn_step 才是本轮真正开始执行的步骤。
        _push_step_status(stream, turn_step, pre_snap.values or {})
        text = await _collect_reply(agent, input_data, config, trace=trace)  # 状态都改好了，这才让 Agent 跑，整轮跑完只取最后一段

        # 跑完这一轮，看看状态机现在什么样
        try:
            snap = await agent.aget_state(config)  # 跑完再读一次状态
            state_step = (snap.values or {}).get("current_step")  # 现在走到哪一步
        except Exception:  # 读不到状态
            app_logger.warning("读取状态机 current_step 失败，本轮禁止生成行程清单")  # 记一条：这种情况不能出清单
            state_step = None  # 步骤当未知
            # 后面好几处直接读 snap.values，给个空的，免得再报一个变量不存在的错
            from types import SimpleNamespace
            snap = SimpleNamespace(values={})  # 造一个空快照，后面的代码不用判空

        # 模型仍可能按旧提示再次调用 go_back_to_*。回退本身没问题，但不能把本轮已经确定性写入的新条件清掉。
        # 发卡片前核对一次，只修复条件字段，不回退模型已经合法推进的步骤。
        _repair: dict = {}
        if _replan and _replan.transport_mode and _replan_req:
            current_req = dict((snap.values or {}).get("user_requirement") or {})
            if current_req.get("transport_types") != _replan_req.get("transport_types"):
                current_req["transport_types"] = list(_replan_req.get("transport_types") or [])
                _repair["user_requirement"] = current_req
        if (_replan and _replan.accommodation.requested
                and (snap.values or {}).get("accommodation_search_preferences") != _replan_accommodation_prefs):
            _repair["accommodation_search_preferences"] = _replan_accommodation_prefs
        if _repair:
            await agent.aupdate_state(config, _repair)
            snap = await agent.aget_state(config)
            state_step = (snap.values or {}).get("current_step")
            app_logger.warning(f"🛡️ 已恢复被重复回退覆盖的重选条件：{list(_repair)}")

        # 这一轮的消息（最近一条用户消息之后的）
        tail: list = []
        for m in reversed((snap.values or {}).get("messages") or []):  # 从最新的消息往回看
            if getattr(m, "type", None) == "human":  # 遇到用户说话就是这一轮的开头
                break  # 到头了
            tail.append(m)  # 收集这一轮产生的消息
        # 这一轮有没有成功交新行程
        itinerary_ready = any(
            # 工具回话里带"已接收 N 天行程结构"，就算行程好了
            getattr(m, "type", None) == "tool" and _BODY_READY_MARK in str(getattr(m, "content", ""))
            for m in tail  # 只看这一轮的
        )  # 判断写完了
        body = (snap.values or {}).get("itinerary_body") or None  # 取逐日行程结构

        # 一个 Agent 回合可能调用状态转换工具并立即进入下一步，例如确认目的地后直接查高铁。
        # 仅在确实推进且不是“行程已经生成完”时更新状态条，避免把已完成后的预算步抢先显示出来。
        if state_step != turn_step and not itinerary_ready:
            _push_step_status(stream, state_step, snap.values or {})

        # 后处理 1：本地游玩没有城际交通，直接跳到住宿步
        _zero_leg, _dep0 = _zero_leg_guard(snap.values or {})
        _zero_note = ""  # 本地游玩的提示语，默认没有
        if state_step == _TRANSPORT_STEP and _zero_leg:  # 在交通步，又没有交通可选
            from app.capabilities.train_multi_segment.train_flow import advance_zero_leg  # 放函数里 import，避免循环导入
            if await advance_zero_leg(conversation_id):  # 由代码直接跳到住宿步，不让模型空转
                _zero_note = (f"出发地与目的地同为{_dep0}，本次为本地游玩，无需城际交通段，"  # 告诉用户为什么跳过交通
                              "直接为您安排住宿。")  # 提示语接上一行
                text = _zero_note  # 回复换成这句话
                state_step = _ACCOMMODATION_STEP  # 步骤也跟着变，下面的住宿后处理才接得上

        # 后处理 2：住宿卡片（酒店服务挂了的时候，卡片里给的是连锁品牌）
        if state_step == _ACCOMMODATION_STEP:
            from app.capabilities.hotel_multi_segment.hotel_flow import (  # 放函数里 import：真身要到第 9 章才写
                auto_select_hotels,  # 代码选定各站住宿
                build_empty_text,
                build_lead_text,  # 卡片上面那句话
                emit_hotel_skill_ui,  # 把住宿卡片推给前端
                hotel_card_mode,  # 要不要发住宿卡片
                latest_hotel_payload,
            )  # 导入写完了
            _hv = snap.values or {}  # 取状态值
            if hotel_card_mode(_hv):  # 这一轮要处理住宿卡片
                if _hv.get("auto_confirm"):  # 全程交给 AI
                    _hp = await auto_select_hotels(conversation_id, _hv)  # 代码按规则代选
                    if _hp:  # 选到了
                        text = ("已按您表单中的住宿档位为您选定各站住宿：\n"  # 把选好的写进回复
                                + "\n".join(f"- {t}" for t in _hp))  # 每站一行
                    else:
                        text = build_empty_text(latest_hotel_payload(conversation_id))
                else:  # 手动模式
                    _hold, _hst = await emit_hotel_skill_ui(stream, conversation_id, _hv)  # 查好候选并推卡片
                    if _hst == "pushed":  # 卡片推出去了
                        text = build_lead_text(_hold)  # 回复换成卡片上面那句话
                    elif _hst == "empty":  # 一个候选都没查到
                        text = build_empty_text(_hold)
            if _zero_note and _zero_note not in text:  # 有本地游玩的提示语，还没写进去
                text = f"{_zero_note}\n\n{text}"  # 放到回复最前面

        # 后处理 3：目的地这一步。拼法见 destination_reply：
        #   - 多城天数不够：代码算、代码写提醒，放在最前面（以前让模型自己算，它把出发城市也算进去，
        #     4 天说成至少要 6 天，然后整轮只劝用户加天数，城市介绍一句没写）。只在进入这一步那一轮写一次；
        #   - 模型写的气温删掉（只删那一句），代码查高德补上，放进那座城自己的介绍里；
        #   - 追问轮（已经在目的地步，用户又说了一句）：用户问的是天气才补天气，没问就不补；
        #   - 不管哪一轮，回复都不能是空的：删完什么都不剩时照样补天气；天气也查不到就说明一句
        if state_step == "destination_recommendation":
            # 这一轮换了目的地，就按刚进入目的地步处理：补新城市的天气、写天数提醒（不当成追问轮跳过）
            text = await _finish_destination_reply(text, snap.values or {}, None if _dest.entry else turn_step, content)

        # 后处理 4：交通卡片（高铁 / 航班 / 自驾）
        if state_step == _TRANSPORT_STEP:
            _vals = snap.values or {}  # 取状态值
            from app.capabilities.train_multi_segment import train_flow as _tf  # 高铁的流程
            from app.capabilities.flight_multi_segment import flight_flow as _ff  # 航班的流程
            from app.capabilities.driving_multi_segment import driving_flow as _df  # 自驾的流程

            # 有的城市没有机场（比如苏州），航班根本查不了。
            from app.capabilities.base.transport import is_mixed_transport, transport_mode_of

            _mixed_modes = is_mixed_transport(_vals)
            _fallback_note = ""
            # 混合交通：按段判断不可达；单方式：整趟判断
            _bad_legs = _ff.unreachable_flight_legs(_vals) if _mixed_modes else []
            _no_air = [] if _mixed_modes else (
                _ff.flight_unreachable_cities(_vals) if _ff.flight_card_mode(_vals) else []
            )
            if _bad_legs:  # 混合交通：只降级不可达的那几段，别的段保持原方式
                from app.services.state_writer import write_state
                _leg_modes = dict(_vals.get("leg_modes") or {})
                for _leg in _bad_legs:
                    _leg_modes[_leg] = "train"
                try:
                    await write_state(agent, config, {"leg_modes": _leg_modes})
                    _vals = {**_vals, "leg_modes": _leg_modes}
                    _fallback_note = (
                        f"「{'、'.join(_bad_legs)}」暂无可直达航班数据（该城市无民用机场或机场码暂未收录），"
                        f"已自动为这些段改查高铁，其他段保持原交通方式。"
                    )
                    app_logger.warning(f"✈️→🚄 混合交通部分航段不可查，只降级：{_bad_legs}")
                    _push_step_status(stream, _TRANSPORT_STEP, _vals)
                except Exception as exc:
                    app_logger.warning(f"⚠️ 混合交通航段降级落库失败（本轮按航班继续）：{exc}")
            elif _no_air:  # 单方式：保持原来的整趟降级
                from app.services.transport_switch_service import switch_transport_mode
                try:
                    _vals = await switch_transport_mode(agent, config, _vals, "train")
                    _fallback_note = (
                        f"「{'、'.join(_no_air)}」暂无可直达的航班数据（该城市无民用机场或机场码暂未收录），"
                        f"已自动为您改查高铁；如仍希望乘机，可回复「换个目的地」重新挑选。"
                    )
                    app_logger.warning(
                        f"✈️→🚄 航班结构性不可查（无机场码城市：{_no_air}），已降级为高铁并交由高铁分支接管"
                    )
                    _push_step_status(stream, _TRANSPORT_STEP, _vals)
                except Exception as exc:  # 写状态失败
                    app_logger.warning(f"⚠️ 航班降级高铁落库失败（本轮按航班分支继续）：{exc}")

            # 高铁、航班、自驾三种按这个顺序看。单方式时只处理第一种；
            # 混合交通（leg_modes 里不止一种）时每种方式各推一张卡片，用户逐张提交
            _mixed_modes = is_mixed_transport(_vals)  # 降级后重算
            _card_texts: list[str] = []
            for _mode, _is_card, _auto, _emit, _lead in (
                    # 高铁：判断、代选、推卡、卡片上那句话，四个函数
                    ("train", _tf.multi_leg_train, _tf.auto_select_train_legs, _tf.emit_train_skill_ui, _tf.build_lead_text),
                    # 航班：同样四个函数
                    ("flight", _ff.flight_card_mode, _ff.auto_select_flights, _ff.emit_flight_skill_ui, _ff.build_lead_text),
                    # 自驾：同样四个函数
                    ("driving", _df.driving_card_mode, _df.auto_select_driving, _df.emit_driving_skill_ui,
                     _df.build_lead_text)):  # 三种交通的表写完了
                if not _is_card(_vals):  # 这一种没有段
                    continue  # 看下一种
                _done_head, _gap_note, _empty_note, _switch_to = _CARD_TEXTS[_mode]  # 取这种交通的四句固定话
                if _vals.get("auto_confirm"):  # 全程交给 AI（混合交通逐种代选，最后一起判断是否推进）
                    _picked = await _auto(conversation_id, _vals)  # 代码按规则代选
                    if _picked:  # 这一种都选好了
                        text = f"{_done_head}：\n" + "\n".join(f"- {t}" for t in _picked)  # 写进回复，每段一行
                        if not _mixed_modes:  # 单方式直接进住宿；混合由 commit_legs 判断是否全选完
                            state_step = _ACCOMMODATION_STEP
                    else:  # 有段没选上
                        # 没选全（有一段没查到，或者那段都没票）就不往下走。模型这一步手里没有查询工具，
                        # 它写的话没有依据，换成一句老实的说明
                        text = (f"⚠️ {_gap_note}，本轮先不确认交通。您可以稍后发送「重新查询」，"
                                f"或直接回复{_switch_to}，我会按新的交通方式重新查询。")  # 文字接上一行（相邻字符串 Python 会自动拼起来）
                else:  # 手动模式（混合交通也走这里）
                    _payload, _st = await _emit(stream, conversation_id, _vals)  # 查好候选并推卡片
                    if _st == "pushed":  # 卡片推出去了
                        text = _lead(_payload)  # 回复换成卡片上面那句话
                    elif _st == "empty":  # 每段都没车
                        text = (f"⚠️ {_empty_note}。您可以稍后发送「重新查询」，"  # 照实说，并告诉用户还能怎么办
                                f"或直接回复{_switch_to}，我会立即按新的交通方式为您查询。")  # 提示语接上一行
                _card_texts.append(text)
                if not _mixed_modes:  # 单方式只处理第一种，后面的不看了
                    break
            if _card_texts:  # 混合时把每张卡片的话拼起来
                text = "\n\n".join(_card_texts)
            if _mixed_modes:  # 混合自动代选：state_step 以 commit_legs 写完的为准（可能还没全选完）
                try:
                    _snap = await agent.aget_state(config)
                    state_step = (_snap.values or {}).get("current_step") or state_step
                except Exception:
                    pass
            # 前面改过交通方式的话，在开头说一声
            for _note in (_fallback_note, _switch_note):
                if _note and _note not in text:  # 有这句话，还没写进回复
                    text = f"{_note}\n\n{text}" if text.strip() else _note  # 放到最前面；回复是空的就只留这句

        # 后处理 5：这一轮交了新行程，用代码把行程和预算表拼成文字，模型自己写的话丢掉
        if itinerary_ready:
            try:  # 取状态值，先兜着
                vals = snap.values or {}  # 拿到状态
            except Exception:  # 取不到
                vals = {}  # 按空字典继续
            rendered = _render_itinerary_body(  # 由代码拼正文：模型只交结构，数字全在状态里
                vals.get("itinerary_body") or [],  # 逐日行程
                vals.get("budget") or {},  # 预算
                vals.get("user_requirement") or {},  # 需求
                vals.get("selected_transport_legs") or [],  # 选定的各段交通
                vals.get("selected_hotels") or [],  # 选定的各站酒店
                leg_prices=vals.get("leg_prices") or {},  # 各段票价
            )  # 参数写完了
            if rendered:  # 拼出来了
                rendered_text = rendered + _INVITE_TAIL  # 正文后面接一句邀请语
                prefix = text.strip()  # 模型写的话先存着，下面要判断要不要记日志
                _req = vals.get("user_requirement") or {}  # 取需求
                _lead = (f"已按 {int(_req.get('travel_days') or 0)} 天行程生成如下安排："  # 开头那句话也由代码写
                         if _req.get("travel_days") else "")  # 没有天数就不写
                text = f"{_lead}\n\n{rendered_text}" if _lead else rendered_text  # 回复换成代码拼的内容
                if prefix:  # 模型这轮还说了别的
                    # 记下丢了多少字，排查时知道它说没说
                    app_logger.warning(f"⚠️ 行程正文分支丢弃模型旁白 {len(prefix)} 字（正文仅由代码渲染）")
                state_step = "budget_summarization"  # 行程交完，进到预算步
                app_logger.info(  # 记一条
                    f"✅ 行程正文已由代码渲染（{len(rendered_text)} 字），引导语由代码生成"  # 正文字数
                    f"（共 {len(text)} 字）"  # 总字数
                )  # 日志写完了

        # 行程步跑完，既没交上行程、也没有一句话（模型给的工具参数坏了，中间件重调一次还是坏的）：
        # 以前什么都不发，用户只看到"正在规划"就没下文了。现在照实说，下一句话中间件会再让模型交一次
        if not text.strip() and not itinerary_ready and state_step == "itinerary_generation":
            # 模型参数坏了什么都没交，不能让用户干等
            text = "⚠️ 这次行程没有生成成功（模型交上来的行程数据格式有误）。请回复「重新生成行程」，我再生成一次。"
            # 记一条
            app_logger.warning("⚠️ 行程步本轮没交上行程、也没有回复文字，已提示用户重新生成")

        # 改天数的说明放在最前面（代码写的，不让模型自己说）。用户提过、但路线上没有的城市被拦下了，也要说一声
        from app.tools.itinerary_tools import off_route_note
        # 交了行程才查有没有路线外的城市
        _route_note = off_route_note((snap.values or {}).get("messages"), snap.values or {}) if itinerary_ready else ""
        # 交通重选说明已在交通分支加过；住宿重选或异常分支则在这里统一兜底，保证确定性条件对用户可见。
        for _note in (_route_note, _days_note, _dest.note, _replan_note):
            if _note and _note not in text:  # 有这句话，还没写进回复
                text = f"{_note}\n\n{text}" if text.strip() else _note  # 放到最前面；回复是空的就只留这句

        # 后处理都做完了才知道最终要说什么，这时再分小段发给前端
        if text.strip():
            await _push_rendered(stream, text)  # 按字速推给前端，再长也有上限
        return text, state_step, itinerary_ready, body  # 把结果交回总调度

    # 闲聊：问天气、问车票的不交给模型瞎答，走代码查
    _intent = detect_intent(content)
    if looks_like_weather_question(content, _intent):  # 问天气（"今天天气不错啊"这种闲聊不算）
        _wx = await try_weather_query(content, stream, intent=_intent, state=pre_snap.values or {})  # 代码查高德回答（带状态补城市/日期）
        app_logger.info(f"[weather] 闲聊通道改推代码直查天气：{content[:30]}")  # 记一条
        return _wx, None, False, None  # 天气答完了，不走状态机
    if _intent.transport_object:  # 问车票或航班
        _wx = await try_direct_ticket_query(content, stream)  # 先试直查
        if _wx:  # 查到了
            app_logger.info(f"[fallback] 闲聊通道改推确定性直查结果：{content[:30]}")  # 记一条
            return _wx, None, False, None  # 直查答完了
        _reply = _query_fallback_text(content, _intent)  # 直查没接住，回一句"告诉我出发地和日期"
        stream.push(make_event(ROLE_ASSISTANT, _reply))  # 推给前端
        return _reply, None, False, None  # 这句话答完了
    return await _stream_plain(content, stream), None, False, None  # 都不沾边才交给模型自由发挥
