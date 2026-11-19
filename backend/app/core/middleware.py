"""步骤中间件：每次调用模型之前，按当前步骤换上这一步的提示词和工具表

一个 Agent 跑完整个规划流程，靠的就是这个中间件：状态机现在在哪一步，
模型就只看到那一步的提示词、只拿到那一步的工具。除此之外它还管三件事：
1. 手动确认模式下，用户没说"确认"就不给推进工具（不让模型自己替用户做决定）；
2. 行程步一定先让模型交结构化行程；
3. 对话历史有问题（工具调用没有结果）或太长时，修一下、裁一下再发给模型
"""
from jinja2 import Template  # Jinja2 模板：把状态变量填进提示词
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse  # 中间件基类，以及一次模型调用的请求和响应
from langchain_core.messages import HumanMessage, ToolMessage  # 判断消息类型、补工具回话要用
from typing import Callable, Any  # Callable 给 handler 标类型；Any 表示什么都行
from app.core.intent import detect_intent  # 词表意图：判断确认语
from app.core.state import TravelState  # 状态结构，给类型提示用
from app.core.store import get_user_memory_service  # 长期记忆服务
from app.utils.logger import app_logger  # 全项目共用的日志对象


# 会推进步骤的工具：调用了它，说明这一步结束了。数查询轮数时遇到它就停，前面的算上一步的
_LOCAL_STEP_TOOLS = {
    "record_requirement_tool",  # 这几个是"本地推进工具"，调到它们说明这轮不是在查数据
    "select_destination_tool",  # 目的地推进工具
    "select_food_tool",  # 餐饮推进工具
    "submit_itinerary_body_tool",  # 提交行程工具
    "summarize_budget_tool",  # 预算工具
}  # 集合写完了

# 这几步不限查询轮数：要让模型把内容完整做完
_NO_ROUND_CAP_STEPS = {
    "requirement_collection",  # 需求步，要来回问，不封顶
    "itinerary_generation",  # 行程步，要提交，不封顶
    "budget_summarization",  # 预算步，要算预算，不封顶
}  # 集合写完了

# 手动模式下，用户说一句话，模型最多连着查几轮数据。超过就把工具收走，让它先回复用户
_MANUAL_MAX_QUERY_ROUNDS = 2


def _is_confirm_reply(text: str) -> bool:  # 判断这句话是不是纯确认语
    """用户这句是不是纯确认（"确认""好的""可以"）。带着修改要求的不算"""
    return detect_intent(text).is_confirm_reply  # 词表判断，整句命中才算


# 手动模式下，用户说"确认"时要强制调用的推进工具
_MANUAL_STEP_SELECT = {
    "destination_recommendation": "select_destination_tool",  # 目的地步确认后调这个工具
    "food_planning": "select_food_tool",  # 餐饮步确认后调这个工具
}  # 映射写完了

# ===== 确认模式说明：三选一，填进各步骤提示词里的 {{ auto_confirm_mode }} =====
# 这里只说"现在是什么模式"；每一步在两种模式下具体怎么做，写在 step_config 各步骤的 {% if auto_confirm %} 里。
# 手动模式下"不确认就不推进"这件事，真正靠的是下面的代码（收走 / 强推 select_* 工具），提示词只是让模型知道
_MANUAL_STEP_MODE = (
    "## 确认模式：手动确认\n"  # 提示词小标题：现在是手动模式
    "每一项都要用户亲自选定、确认后才推进：\n"  # 告诉模型要等用户确认
    # 没有 select_ 工具，就说明用户还没确认
    "- 工具表里没有本步骤的 select_* 工具，说明用户还没确认。这一轮只展示和询问，不要说\"已选定\"\"已确认\"\"已记录\"。\n"
    # 用户确认了，系统才放出工具
    "- 用户回复纯确认语（确认/好的/可以…）时，系统会放出 select_* 工具并要求你调用它，调用即推进到下一步。\n"
    "- 一轮只做本步骤的事，不要提前写后面步骤的内容；同一份候选清单一轮只写一次。"  # 只做这一步的事，防止抢跑
)  # 手动模式说明写完了

_AUTO_CONFIRM_MODE = (  # 自动确认模式的说明，渲染时塞进提示词
    "## 确认模式：自动确认\n"  # 提示词小标题
    # 告诉模型直接选定，不要提问
    "用户已勾选\"全程交给 AI 自动确认\"：需要选择时按本步骤的规则直接选定并推进，不要提问，也不要等用户确认。"
)  # 说明写完了

# 交通、住宿这两步是用户在卡片上自己选、自己提交的，模型手里没有 select_* 工具，
# 上面那段通用说明（"用户确认后系统会给你 select_* 工具"）在这两步不成立，换一段
_CARD_STEPS = ("transport_planning", "accommodation_planning")
_MANUAL_CARD_MODE = (  # 卡片步的说明：选择由用户在卡片上完成
    "## 确认模式：手动确认\n"  # 提示词小标题
    # 告诉模型不用请用户确认
    "这一步由用户在卡片上自己选、自己提交，提交后系统自动进入下一步。你不用请用户确认，也不要说\"已选定\"\"已确认\"。"
)  # 说明写完了

# 行程生成、预算这两步是"出结果"的步骤，没有"候选 → 确认"这一环
_PRODUCE_STEPS = ("itinerary_generation", "budget_summarization")

# 手动模式下这两步要换一段说明：通用的手动说明会让模型以为"没确认就只能展示"，
# 结果出完行程还反问一句"请确认"就停了，清单要拖到下一轮才出来
_MANUAL_PRODUCE_MODE = (
    "## 确认模式：手动确认（产出阶段）\n"  # 提示词小标题
    # 告诉模型这一步不用问满意不满意
    "这一步没有\"候选 → 确认\"环节：不要问\"请确认是否满意\"\"是否需要调整\"，按本步骤的说明直接处理用户的消息。"
    "行程正文和预算表都由系统渲染，你不用自己写。"  # 正文和预算表由系统渲染，模型不用写
)  # 说明写完了


def _itinerary_submitted(msgs: list, success_only: bool = False) -> bool:  # 这一轮有没有提交过行程
    """这一轮（最近一条用户消息之后）有没有调用过 submit_itinerary_body_tool

    success_only=True 时只算提交成功的（工具返回"✅ 已接收 N 天行程结构"），没通过检查的那次不算
    """
    for m in reversed(msgs or []):  # 从最新的消息往回看
        if getattr(m, "type", None) == "human":  # 遇到用户说话就停
            return False  # 遇到用户说话还没找到，就是没提交
        # 这条是提交行程工具的回话
        if getattr(m, "type", None) == "tool" and getattr(m, "name", "") == "submit_itinerary_body_tool":
            if not success_only or "已接收" in str(getattr(m, "content", "")):  # 只要求调过，或者要求回话里带"已接收"
                return True  # 算提交过
    return False  # 都没有

_TOOL_ABORTED_HINT = (  # 工具没跑完时补给模型的提示
    "【系统提示】该工具调用未执行完成（回合内被中断），没有可用结果，请勿据此作答。"  # 提示内容
)  # 常量写完了
_TOOL_INVALID_HINT = (  # 工具参数坏了时补给模型的提示
    # 提示内容
    "【系统提示】该工具调用的参数不是合法 JSON，系统没有执行，没有任何结果。需要的话请重新调用并传完整参数。"
)  # 常量写完了

def _repair_dangling_tool_calls(msgs: list) -> tuple[list, int, int]:  # 补全残缺的工具调用：模型接口要求每个调用都有回话
    """修一下对话历史里不成对的工具调用

    模型发起了工具调用、却没有对应的工具结果（比如上一轮中途被打断），接口会直接报 400，整个会话就卡死了。
    这里给缺结果的调用补一条"没执行完"的结果，再把找不到对应调用的孤零零的工具结果删掉。
    返回 (修好的消息列表, 补了几条, 删了几条)；不需要修的时候原样返回，不复制
    """
    out: list = []  # 修好后的消息放这
    inserted = dropped = 0  # 补了几条、丢了几条
    i, n = 0, len(msgs)  # i 是当前位置，n 是总数
    while i < n:  # 一条条往后看
        m = msgs[i]  # 当前这条
        mtype = getattr(m, "type", None)  # 它的类型
        # 这是一条发起了工具调用的模型消息
        if mtype == "ai" and (getattr(m, "tool_calls", None) or getattr(m, "invalid_tool_calls", None)):
            out.append(m)  # 原样留下
            # 记下这条消息发起的每个调用，后面跟着的工具结果对上一个划掉一个
            pending = {
                tc.get("id"): (tc.get("name"), _TOOL_ABORTED_HINT)  # 每个正常调用都先记为没回话
                for tc in m.tool_calls if tc.get("id")  # 只记有 id 的
            }  # 字典写完了
            # 参数不是合法 JSON 的调用（invalid_tool_calls）：LangChain 不执行它，Agent 当成"没调工具"直接收尾；
            # 可 langchain_openai 发请求时会把它和正常调用一起写进 tool_calls，没有结果就 400，以后每句话都 400
            pending.update({
                tc.get("id"): (tc.get("name"), _TOOL_INVALID_HINT)  # 参数坏掉的调用也要配一条回话
                for tc in (getattr(m, "invalid_tool_calls", None) or []) if tc.get("id")  # 只记有 id 的
            })  # 更新写完了
            j = i + 1  # 往后看紧跟着的工具回话
            while j < n and getattr(msgs[j], "type", None) == "tool":  # 后面还是工具回话
                pending.pop(getattr(msgs[j], "tool_call_id", None), None)  # 这个调用有回话了，从待补里划掉
                out.append(msgs[j])  # 回话原样留下
                j += 1  # 看下一条
            # 剩下没对上的，补一条"没执行完"
            for tid, (tname, hint) in pending.items():
                out.append(ToolMessage(  # 没有回话的调用，补一条提示
                    content=hint, tool_call_id=tid, name=tname or "tool"  # 带上提示内容、调用 id 和工具名
                ))  # 补好一条
                inserted += 1  # 计数加 1
            i = j  # 跳过刚才看过的工具回话
            continue  # 接着看下一条
        # 前面没有对应调用的工具结果，直接丢掉
        if mtype == "tool":
            dropped += 1  # 记下丢了一条
            i += 1  # 看下一条
            continue  # 接着循环
        out.append(m)  # 其他消息原样留下
        i += 1  # 看下一条
    if inserted or dropped:  # 真的改过
        return out, inserted, dropped  # 返回新列表和改动数
    return msgs, 0, 0  # 没改就返回原列表，省得重建请求


def _invalid_call_note(response) -> str:  # 看模型这次的工具调用是不是全坏了，返回说明文字
    """模型这次的工具调用全是坏的（参数不是合法 JSON，一个都执行不了）时，返回一句说明；正常返回空字符串

    只要有一个能执行的调用就不算：Agent 会先执行它，再回到模型，那时上面的修历史会给坏的那个补上"没执行"
    """
    msgs = getattr(response, "result", None) or [response]  # 响应里的消息；取不到就把响应本身当消息
    ai = next((m for m in reversed(msgs) if getattr(m, "type", None) == "ai"), None)  # 从后往前找最后一条模型消息
    bad = getattr(ai, "invalid_tool_calls", None) or []  # 取参数坏掉的调用
    if not bad or getattr(ai, "tool_calls", None):  # 没坏，或者还有正常的调用
        return ""  # 不用重调
    args = str(bad[0].get("args") or "")  # 坏掉的参数文字
    # 工具名、参数字数、结尾几个字、错误原因，够排查用
    return f"{bad[0].get('name')}，参数 {len(args)} 字，结尾「{args[-40:]}」，{bad[0].get('error') or ''}"[:300]


# ============== 对话太长时裁掉最早的几轮 ==============
# 只裁发给模型的这一份，checkpoint 里存的完整历史不动。
# 只在用户消息那里下刀，不会把一次工具调用和它的结果切成两半
_WINDOW_TRIGGER = 40   # 超过这么多条才裁
_WINDOW_KEEP = 24      # 至少留这么多条

def _trim_window(msgs: list) -> list:  # 裁上下文窗口：只在用户轮的边界切
    """按用户轮把最早的历史裁掉；找不到能下刀的地方就原样返回"""
    if len(msgs) <= _WINDOW_TRIGGER:  # 消息不多就不裁
        return msgs  # 原样返回
    last_human = -1  # 记最后一条用户消息的位置，-1 表示还没找到
    for i in range(len(msgs) - 1, -1, -1):  # 从后往前找
        if isinstance(msgs[i], HumanMessage):  # 找到用户消息
            last_human = i  # 记下位置
            break  # 到头了，不再往前数
    if last_human <= 0:  # 没有用户消息，或者它就在最前面
        # 前面没有更早的用户轮可以裁
        return msgs
    cut = min(len(msgs) - _WINDOW_KEEP, last_human - 1)  # 裁到哪里：留够条数，也不能切到最后一轮
    for i in range(cut, -1, -1):  # 从切点往前找用户消息
        if isinstance(msgs[i], HumanMessage):  # 找到了，在这里切
            kept_system = [m for m in msgs[:i] if getattr(m, "type", None) == "system"]  # 系统消息要留着
            return kept_system + msgs[i:]  # 系统消息加上这一轮往后的消息
    return msgs  # 没找到合适的切点就不裁

class StepConfigMiddleware(AgentMiddleware):  # 按步骤收放工具的中间件：真正保证流程的是它
    """按 current_step 给模型换提示词和工具表"""

    def __init__(self, step_config: dict):  # 构造方法，收七步配置
        """step_config：get_step_config() 返回的各步骤配置"""
        self._step_config = step_config  # 存起来，每次调模型都要查

    async def awrap_model_call(  # 每次调模型之前都会先走这个方法
            self,  # 方法本身
            request: ModelRequest,  # 这次模型调用的请求
            handler: Callable[[ModelRequest], ModelResponse]  # handler：真正去调模型的函数
    ) -> ModelResponse:  # 返回模型的结果
        """每次调用模型前都会走到这里"""
        state: TravelState = request.state  # 当前状态：这个会话走到哪、选了什么都在这
        state_dict = dict(state) if hasattr(state, "items") else {}  # 复制成普通字典，后面要往里加模板变量，不动原状态
        current_step = state.get("current_step", "requirement_collection")  # 当前步骤，没有就从需求收集开始
        user_id = state.get("user_id")  # 用户 id，查长期记忆要用

        # 老会话存的需求里可能没有这三个预选字段，模板里一取就报错，先补成空列表
        _req = state_dict.get("user_requirement")
        if isinstance(_req, dict):  # 需求是字典才处理
            _req = dict(_req)  # 复制一份再改，别动状态里的原件
            for _k in ("transport_types", "food_preferences", "accommodation_types"):  # 这三个列表字段旧数据可能没有
                _req.setdefault(_k, [])  # 没有就补成空列表，模板渲染才不报错
            state_dict["user_requirement"] = _req  # 补好的放回模板变量

        app_logger.info(f"📋 用户ID: {user_id}")  # 记一条，排错时看是谁
        app_logger.info(f"📍 当前步骤: {current_step}")  # 记一条，排错时看在哪一步

        if current_step not in self._step_config:  # 不认识的步骤直接报错，别硬跑
            app_logger.error(f"❌ 未知步骤: {current_step}")  # 记一条
            raise ValueError(f"未知步骤: {current_step}")  # 抛出去，不让模型乱跑

        # 取这一步的配置，先看它要求的字段都有没有
        step_config = self._step_config[current_step]
        for required_field in step_config["requires"]:  # 这一步要求状态里已有的字段，挨个查
            if required_field not in state or state[required_field] is None:  # 缺了说明流程走乱了
                error_msg = f"步骤 {current_step} 需要完整状态: {required_field} 未设置"  # 说清楚缺了哪个字段
                app_logger.error(f"❌ {error_msg}")  # 记一条
                raise ValueError(error_msg)  # 报错，不让模型在缺数据的情况下乱写

        # ========== 用户的长期记忆（偏好、去过的地方），拼到提示词最后 ==========
        memory_prompt = ""  # 长期记忆先给空
        if user_id:  # 有用户 id 才查
            try:  # 下面算模板变量，再渲染提示词
                service = await get_user_memory_service()  # 拿长期记忆服务
                memory_prompt = await service.format_memory_for_prompt(user_id)  # 把用户偏好拼成一段文字
                if memory_prompt:  # 有长期记忆
                    app_logger.info(f"💾 已加载用户长期记忆: {user_id}")  # 记一条
                else:  # 其余步骤
                    app_logger.info(f"📝 用户首次使用，暂无历史记忆: {user_id}")  # 第一次来的用户没有记忆，很正常
            except Exception as e:  # 记忆只是加分项，失败了不拦路
                app_logger.warning(f"⚠️ 加载长期记忆失败: {e}")  # 记一条，继续往下走

        # ========== 渲染提示词 ==========
        # 提示词是 Jinja2 模板，状态里的字段可以直接用，下面再补几个代码算好的变量
        try:
            state_dict["user_memory"] = memory_prompt  # 长期记忆放进模板变量
            # 确认模式按状态三选一。以前让模型自己从对话里看"有没有勾自动确认"，它经常看错，
            # 手动模式也自己替用户选了交通、酒店，所以改成代码判断好直接告诉它
            if state.get("auto_confirm"):
                state_dict["auto_confirm_mode"] = _AUTO_CONFIRM_MODE  # 告诉模型：这一轮不用等用户确认
            elif current_step in _PRODUCE_STEPS:  # 行程、预算这种产出步
                state_dict["auto_confirm_mode"] = _MANUAL_PRODUCE_MODE  # 手动模式下产出步的说明
            elif current_step in _CARD_STEPS:  # 交通、住宿这种卡片步
                state_dict["auto_confirm_mode"] = _MANUAL_CARD_MODE  # 手动模式下卡片步的说明
            else:  # 其余步骤
                state_dict["auto_confirm_mode"] = _MANUAL_STEP_MODE  # 手动模式的通用说明
            # 每天在哪座城市。和订的车票、酒店是同一套算法，模型照着填，行程就和车票、酒店对得上
            day_cities: list = []
            if current_step in _PRODUCE_STEPS:  # 只有产出步才用得上
                from app.tools.itinerary_tools import _day_city_map  # 放在函数里 import，避免循环导入
                day_cities = _day_city_map(state)  # 代码算好每天的城市，不让模型自己推
            state_dict["day_cities"] = day_cities  # 塞进模板变量
            # 交通日几点走几点到、哪些时段写哪些空着（和行程检查同一套规则，见 itinerary_tools._slot_plan）
            frame_lines: list = []
            if current_step in _PRODUCE_STEPS:  # 只有产出步才用得上
                from app.core.trip_schedule import day_frames  # 放函数里 import
                from app.tools.itinerary_tools import frame_prompt_lines  # 放函数里 import
                frame_lines = frame_prompt_lines(day_frames(state), str(  # 交通日按班次时刻算好，写成给模型看的几行
                    (state_dict.get("user_requirement") or {}).get("departure_city") or ""))  # 出发城市，一路防 None
            state_dict["frame_lines"] = frame_lines  # 塞进模板变量
            # 多城天数下限由代码算好再告诉模型（以前让模型自己算，会把出发城市也算进去，4 天说成至少要 6 天）
            from app.core.trip_schedule import day_floor
            _r = state_dict.get("user_requirement") or {}  # 取需求，没有就用空字典
            _cities, _need = day_floor(str(_r.get("departure_city") or ""),  # 算目的地城市和天数下限
                                       # 目的地优先用选定的
                                       str(state.get("selected_destination") or _r.get("destination") or ""))
            state_dict["dest_cities"] = _cities  # 目的地城市放进模板
            state_dict["day_floor"] = _need  # 天数下限放进模板
            # 天数够不够也由代码算，模板只管怎么说
            state_dict["days_short"] = bool(_need) and int(_r.get("travel_days") or 0) < _need
            # 这一轮已经成功交过行程了：预算步就只回一句话，不要再交一次
            state_dict["submitted_this_turn"] = _itinerary_submitted(state.get("messages"), success_only=True)
            # **state_dict 把字典里的每个键都当成模板变量传进去
            system_prompt = Template(step_config["prompt"]).render(**state_dict)

            if memory_prompt:  # 有长期记忆
                system_prompt = f"{system_prompt}\n\n{memory_prompt}"  # 拼在提示词最后面

        except KeyError as e:  # 模板变量缺了也别崩
            app_logger.warning(f"⚠️ 提示词变量缺失: {e}, 使用原始模板")  # 记一条
            system_prompt = step_config["prompt"]  # 退回原始模板，至少这一轮能跑

        tools = step_config["tools"]  # 这一步默认给的工具
        forced_tool_choice: Any | None = None  # 要不要强制调某个工具，默认不强制

        # ========== 行程步：先强制交结构化行程 ==========
        # 光在提示词里要求不管用：模型经常只算个预算就收尾，行程一直没交，正文和清单都出不来。
        # 所以还没有行程时，直接用 tool_choice 指定它调用 submit_itinerary_body_tool。
        # 第一次没过检查时，工具会把缺的地方退回来让模型补（见 submit_itinerary_body_tool），所以第二次也要强推；
        # 这一轮交过两次还没成功就不推了，免得没通过检查时一直重复交
        _tries = 0
        for _m in reversed(state.get("messages") or []):  # 从最新的消息往回看
            if getattr(_m, "type", None) == "human":  # 遇到用户说话就是这一轮的开头
                break  # 到头了，不再往前数
            # 这是一次提交行程的工具结果
            if getattr(_m, "type", None) == "tool" and getattr(_m, "name", "") == "submit_itinerary_body_tool":
                _tries += 1  # 次数加 1
        # 行程步还没有行程：强推第一次；任何一步被退回过一次（缺时段、条目太短）：强推第二次，
        # 不然模型可能只回一句"已更新"，改的行程根本没交上去
        if (current_step == "itinerary_generation" and not state.get("itinerary_body")) or _tries == 1:
            # 还没交成功、提交不到 2 次
            if (not _itinerary_submitted(state.get("messages"), success_only=True) and _tries < 2
                    and any(getattr(t, "name", "") == "submit_itinerary_body_tool"  # 而且工具表里确实有提交工具
                            for t in tools)):  # 从工具表里找
                forced_tool_choice = "submit_itinerary_body_tool"  # 强推提交工具，不许模型只写一段话就走
                app_logger.info("🔒 行程步：强制调用 submit_itinerary_body_tool 落库正文")  # 记一条

        # ========== 手动模式：用户没说"确认"，就不给推进工具 ==========
        # 只靠提示词拦不住：模型一轮里会"查数据 → 展示 → 直接推进"一口气做完，用户根本没机会选。
        # 所以只有用户这一轮回的是纯确认语，才把 select_* 工具给它；
        # 用户说"选第二个吧"这种也不给，先让模型把详情列出来问"确认吗"，下一轮用户说"确认"才推进
        if not state.get("auto_confirm"):
            msgs = state.get("messages") or []  # 这一轮的消息
            last_is_human = bool(msgs) and getattr(msgs[-1], "type", None) == "human"  # 最后一条是不是用户说的
            last_text = str(getattr(msgs[-1], "content", "") or "") if last_is_human else ""  # 取用户最后这句话
            user_confirmed = _is_confirm_reply(last_text)  # 是不是纯确认语，"选第二个吧"不算
            allowed_select = set()  # 这一轮放行哪些 select_ 工具，默认一个都不放
            if last_is_human and user_confirmed:  # 用户说的就是确认
                allowed_select |= {"select_destination_tool", "select_food_tool"}  # 才放行推进工具
            # 表单上已经勾了餐饮偏好，就直接放行 select_food_tool：用户事先选过了，再问一遍很烦
            if (state_dict.get("user_requirement") or {}).get("food_preferences"):
                allowed_select.add("select_food_tool")  # 餐饮这步不用再等确认
            kept = [  # 把没放行的 select_ 工具收走，模型想替用户做主也做不到
                t for t in tools  # 从工具表里挑
                if not getattr(t, "name", "").startswith("select_")  # 不是 select_ 开头的都留着
                or getattr(t, "name", "") in allowed_select  # select_ 开头的只留放行的
            ]  # 列表写完了
            # 查询轮数封顶：模型拿不到推进工具时，会换着工具一直查下去（有一次在交通步连查了 6 轮）。
            # 从后往前数这一步里调了几轮工具，遇到推进步骤的工具就停（再往前是上一步的事）。
            # 出结果的步骤不封顶，不然正文和预算出不来
            if not last_is_human and current_step not in _NO_ROUND_CAP_STEPS:
                rounds = 0  # 数连查了几轮
                for m in reversed(msgs):  # 从最新的消息往回看
                    if getattr(m, "type", None) == "human":  # 遇到用户说话就停
                        break  # 到头了
                    if getattr(m, "type", None) == "ai" and getattr(m, "tool_calls", None):  # 这条是模型发起的工具调用
                        names = {tc.get("name") for tc in m.tool_calls}  # 这一轮调了哪些工具
                        if names & _LOCAL_STEP_TOOLS:  # 有推进工具，说明这轮是推进步骤的
                            break  # 这一轮是推进步骤的，再往前属于上一步
                        rounds += 1  # 查询轮数加 1
                if rounds >= _MANUAL_MAX_QUERY_ROUNDS:  # 查够了
                    app_logger.info(  # 记一条
                        f"🔒 手动模式闸门：{current_step} 已调用 {rounds} 轮查询工具，"  # 哪一步、查了几轮
                        f"清空工具表强制输出清单收尾"  # 日志接上一行
                    )  # 日志写完了
                    kept = []  # 清空工具表，模型只能老老实实写内容收尾
            if len(kept) != len(tools):  # 工具被收走过
                app_logger.info(  # 记一条
                    # 还剩几个工具
                    f"🔒 手动模式闸门：用户尚未确认，最终可用 {len(kept)}/{len(tools)} 个工具，等待选择"
                )  # 日志写完了
            tools = kept  # 换成收过的工具表

            # 用户说了"确认"：直接指定模型调用这一步的推进工具。
            # 不然模型可能只回一句"好的，已确认"，状态机却没动，会话就卡在这一步了
            forced_name = _MANUAL_STEP_SELECT.get(current_step)
            if (last_is_human and user_confirmed and forced_name  # 用户确认了，而且工具还在表里
                    and any(getattr(t, "name", "") == forced_name for t in tools)):  # 而且工具确实在表里
                forced_tool_choice = forced_name  # 强推它：放行加强推，两件事合起来才管用
                app_logger.info(f"🔒 手动模式确认轮：强制调用 {forced_name} 推进到下一步")  # 记一条

        # ========== 修历史、裁窗口（只改这一次发给模型的，不改 checkpoint） ==========
        req_messages = list(getattr(request, "messages", None) or [])  # 取这次要发给模型的消息
        rebuilt = False  # 消息改过没有
        if req_messages:  # 有消息才检查
            # 补全残缺的工具调用，不然模型接口直接报错
            req_messages, patched_in, patched_out = _repair_dangling_tool_calls(req_messages)
            if patched_in or patched_out:  # 真的补过
                app_logger.warning(  # 记一条
                    f"🩹 检测到残缺工具调用历史：补入 {patched_in} 条 ToolMessage、"  # 补了几条
                    # 丢了几条，只修本次请求
                    f"丢弃 {patched_out} 条孤立 ToolMessage（仅修本次请求，不改 checkpoint）"
                )  # 日志写完了
                rebuilt = True  # 记一下改过了
            windowed = _trim_window(req_messages)  # 按用户轮裁窗口，不从半轮中间切
            if len(windowed) != len(req_messages):  # 真的裁掉了
                app_logger.info(  # 记一条
                    # 丢了几条
                    f"🪟 上下文窗口裁剪：丢弃最旧 {len(req_messages) - len(windowed)} 条消息"
                    # 保留几条，只改本次请求
                    f"（按用户轮边界对齐，保留 {len(windowed)} 条；仅改本次请求，checkpoint 不动）"
                )  # 日志写完了
                req_messages = windowed  # 换成裁好的消息
                rebuilt = True  # 记一下改过了
            if rebuilt:  # 改过才要换
                request = request.override(messages=req_messages)  # 只改这次请求，checkpoint 里的历史不动

        # 一次性换上提示词、工具表，需要的话再指定 tool_choice
        modified_request = request.override(
            system_prompt=system_prompt,  # 换上渲染好的提示词
            tools=tools,  # 换上收放过的工具表
            **({"tool_choice": forced_tool_choice} if forced_tool_choice else {})  # 要强推才带 tool_choice
        )  # 换好了

        app_logger.info(f"✅ 已注入步骤配置: {len(tools)} 个工具")  # 记一条

        # 模型的工具调用全坏了时，Agent 不执行、直接收尾：这一轮用户什么都收不到，坏调用还存进历史，
        # 下一句话起接口一直报 400。所以当场重调一次，坏的那次不存；重调还坏就交给下一轮的修历史
        response = await handler(modified_request)
        note = _invalid_call_note(response)  # 再查一遍
        if note:  # 还是坏的
            # 记一条，告诉排查的人坏在哪
            app_logger.warning(f"⚠️ 模型的工具调用参数不是合法 JSON，没有执行（{note}），重新调用一次模型")
            response = await handler(modified_request)  # 当场重调一次，比让整轮失败划算
            note = _invalid_call_note(response)  # 再查一遍
            if note:  # 还是坏的
                # 两次都坏就放弃，执行器会提示用户重新生成
                app_logger.warning(f"❌ 重新调用后工具调用参数仍不合法（{note}），本轮不执行")
        return response  # 把模型的结果交回去