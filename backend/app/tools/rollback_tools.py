"""回退工具：用户说"换个目的地 / 交通改一下 / 预算太高"时回到对应的步骤，并把后面步骤的数据一起清掉

真正干活的是 _go_back 这一个函数；下面 7 个 go_back_to_* 是给模型用的入口，
工具名和说明就是写给模型看的"什么时候该用我"
"""
from langchain.tools import tool, ToolRuntime  # tool 把函数包成工具；ToolRuntime 让工具读得到状态
from langchain_core.messages import ToolMessage  # 工具的回话，模型靠它知道结果
from langgraph.types import Command  # Command：工具用它直接改状态
from app.core.state import CLEAR  # CLEAR：要真正清空字段时传它
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.core.intent import detect_intent  # 词表意图：判断用户是不是真的想回退


# 全部步骤，按先后顺序
ALL_STEPS = [
    "requirement_collection",       # 1 需求收集
    "destination_recommendation",   # 2 目的地推荐
    "transport_planning",           # 3 交通规划
    "accommodation_planning",       # 4 住宿规划
    "food_planning",                # 5 餐饮规划
    "itinerary_generation",         # 6 行程生成
    "budget_summarization",         # 7 预算汇总（最后一步）
]  # 七步的顺序写完了


STEP_LABELS = {  # 步骤的中文名，回话里用
    "requirement_collection": "需求收集",  # 需求收集
    "destination_recommendation": "目的地推荐",  # 目的地推荐
    "transport_planning": "交通规划",  # 交通规划
    "accommodation_planning": "住宿规划",  # 住宿规划
    "food_planning": "餐饮规划",  # 餐饮规划
    "itinerary_generation": "行程生成",  # 行程生成
    "budget_summarization": "预算汇总",  # 预算汇总
}  # 字典写完了


# 每一步产出的状态字段。回退到某一步时，这一步和它后面所有步骤的字段都要清掉
STEP_STATE_FIELDS = {
    "requirement_collection": ["user_requirement"],  # 需求步产生的字段
    "destination_recommendation": ["selected_destination"],  # 目的地步产生的字段
    # 交通步产生的字段
    "transport_planning": ["selected_transport", "selected_transport_legs", "leg_selections", "leg_prices",
                           "leg_modes", "leg_search_preferences"],
    # 住宿步产生的字段
    "accommodation_planning": ["selected_accommodation_types", "selected_hotels", "stay_prices",
                               "accommodation_search_preferences"],
    "food_planning": ["selected_food_types"],  # 餐饮步产生的字段
    "itinerary_generation": ["itinerary", "itinerary_body", "itinerary_draft"],  # 行程步产生的字段
    "budget_summarization": ["budget"],  # 预算步产生的字段
}  # 字典写完了

# 这三个字段挂了"写 None 不算数"的合并规则（见 core/state.py），要写 CLEAR 才能真正清空
_CLEAR_BY_MARK = {"itinerary", "itinerary_body", "budget"}


def rollback_state_update(target_step: str) -> dict:
    """生成回退状态；服务层复用它完成“写新条件 + 回退 + 清旧结果”的原子更新。"""
    state_update: dict = {"current_step": target_step}
    for step in ALL_STEPS[ALL_STEPS.index(target_step):]:
        for field in STEP_STATE_FIELDS.get(step, []):
            state_update[field] = CLEAR if field in _CLEAR_BY_MARK else None
    return state_update


def _go_back(runtime, target_step: str, reason: str) -> Command:  # 真正执行回退：回到哪一步，就清掉那一步及之后的数据
    """回到 target_step，并清掉这一步和后面所有步骤的数据

    一定要连后面的一起清：比如回到交通步换了方式，旧的行程、预算还留着的话，
    后面渲染出来的内容就和新交通对不上了
    """
    current_step = (runtime.state or {}).get("current_step", "unknown")  # 现在在哪一步
    app_logger.info(f"执行回退: {current_step} -> {target_step}，原因：{reason}")  # 记一条，排查时能看到回退路径

    state_update = rollback_state_update(target_step)

    # 回到目的地步：需求里原来写的目的地（表单上的"上海、天津"）也作废，换成用户这句话里点名的城市，没点名就空着。
    # 以前只清了 selected_destination，目的地步的天气、天数下限、提示词都退回去读需求里的旧目的地：
    # 用户说"想去福州和厦门"，回复里却补上了上海、天津的天气
    if target_step == "destination_recommendation" and (runtime.state or {}).get("user_requirement"):
        from app.core.intent import named_cities  # 放函数里 import
        req = dict(runtime.state["user_requirement"])  # 复制一份需求再改
        # 目的地换成用户这句话里提到的城市，旧目的地不留
        req["destination"] = "、".join(named_cities(_recent_human_text(runtime.state), str(req.get("departure_city") or "")))
        req["city_stays"] = []  # 换目的地后旧的每站天数不再对应
        state_update["user_requirement"] = req  # 写回状态
        # 记一条
        app_logger.info(f"回退到目的地步：需求里的目的地 {runtime.state['user_requirement'].get('destination')!r} → {req['destination']!r}")

    state_update["messages"] = [ToolMessage(  # 给模型回话
        # 告诉模型回到了哪一步、为什么、清了什么
        content=f"已回退到【{STEP_LABELS[target_step]}】阶段\n原因: {reason}\n已清除后续步骤的数据",
        tool_call_id=runtime.tool_call_id,  # 对应这次工具调用
    )]  # 消息写完了
    return Command(update=state_update)  # 一次写进状态


# ============== 回退前先确认用户真的说了要回退 ==============
# 需求、目的地、交通这三种回退会清掉很多已经选好的东西。模型有时会自作主张地回退，
# 所以先看用户最近一句话里有没有"换 / 改 / 重新选"之类的说法，没有就不回退

def _recent_human_text(state) -> str:  # 取用户最近说的一句话
    """最近一条用户消息的文字"""
    try:  # 消息可能有问题，先兜着
        for m in reversed((state or {}).get("messages") or []):  # 从最新的消息往回看
            if getattr(m, "type", None) == "human":  # 找到用户消息
                return str(getattr(m, "content", "") or "")  # 返回它的文字
    except Exception:  # 出错也不要紧
        pass  # 直接忽略
    return ""  # 没找到返回空串


def _guard_back(runtime, key: str, tool_desc: str) -> Command | None:  # 回退闸门：用户没明说就拒绝，防止模型自作主张
    """用户没明确说要回退就拒绝（返回一个拒绝的 Command）；说了就返回 None 放行"""
    text = _recent_human_text(runtime.state)  # 取用户最近说的话
    if text and detect_intent(text).wants_back(key):  # 真的说了要回退
        return None  # 放行，返回 None
    app_logger.info(f"[guard] 用户未明确要求{tool_desc}，拒绝自动回退")  # 记一条
    what = {"destination": "换目的地", "transport": "换交通方式"}.get(key, "重新规划")  # 给用户看的说法
    return Command(update={  # 拒绝回退，状态不动
        "messages": [  # 只给模型回话
            ToolMessage(  # 工具的回话消息
                content=(f"未检测到您要求『{tool_desc}』。若您确实想{what}，"  # 告诉模型没检测到回退意图
                         # 提示语接上一行
                         f"请直接在对话中说明（如『换个目的地』『重新选』），我会照办；当前继续本步骤"),
                tool_call_id=runtime.tool_call_id,  # 对应这次工具调用
            )  # 回话写完了
        ]  # 消息列表写完了
    })  # 状态更新写完了


# ============== 给模型用的 7 个回退入口 ==============

@tool  # 把下面的函数包成工具
def go_back_to_requirement(  # 回到需求步
        reason: str = "用户需要修改旅行需求",  # 回退原因，模型可以改写
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到需求收集步骤，从头开始规划。会清掉已经收集和选好的所有内容。

    什么时候用：用户说"我想重新规划""从头开始""出发日期要改""人数不对"

    参数：
    - reason: 回退原因（可选）
    """
    # 闸门拦下就返回拒绝，放行才真正回退
    return _guard_back(runtime, "requirement", "重新规划") or _go_back(runtime, "requirement_collection", reason)


@tool  # 把下面的函数包成工具
def go_back_to_destination(  # 回到目的地步
        reason: str = "用户需要重新选择目的地",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到目的地推荐步骤。保留用户需求，清掉目的地和之后选好的内容。

    什么时候用：用户说"换个目的地""这个地方不想去了""有没有其他推荐""目的地选错了"

    参数：
    - reason: 回退原因（可选）
    """
    # 闸门拦下就返回拒绝，放行才真正回退
    return _guard_back(runtime, "destination", "更换目的地") or _go_back(runtime, "destination_recommendation", reason)


@tool  # 把下面的函数包成工具
def go_back_to_transport(  # 回到交通步
        reason: str = "用户需要更换交通方式",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到交通规划步骤。保留需求和目的地，清掉交通和之后选好的内容。

    什么时候用：用户说"不想坐飞机了""改成高铁""还是自驾吧""交通方式重新选"

    参数：
    - reason: 回退原因（可选）
    """
    # 闸门拦下就返回拒绝，放行才真正回退
    return _guard_back(runtime, "transport", "更换交通方式") or _go_back(runtime, "transport_planning", reason)


@tool  # 把下面的函数包成工具
def go_back_to_accommodation(  # 回到住宿步
        reason: str = "用户需要调整住宿偏好",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到住宿规划步骤。保留需求、目的地、交通，清掉住宿和之后的内容。

    什么时候用：用户说"住宿要求改一下""想住民宿""酒店太贵了""换个住宿类型"

    参数：
    - reason: 回退原因（可选）
    """
    return _go_back(runtime, "accommodation_planning", reason)  # 这一步不过闸门，直接回退


@tool  # 把下面的函数包成工具
def go_back_to_food(  # 回到餐饮步
        reason: str = "用户需要调整餐饮偏好",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到餐饮规划步骤。保留需求、目的地、交通、住宿，清掉餐饮和之后的内容。

    什么时候用：用户说"餐饮偏好改一下""想多吃特色美食""简单点就行"

    参数：
    - reason: 回退原因（可选）
    """
    return _go_back(runtime, "food_planning", reason)  # 直接回退


@tool  # 把下面的函数包成工具
def go_back_to_itinerary(  # 回到行程步
        reason: str = "用户需要调整行程安排",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到行程生成步骤。保留所有选择，只清掉行程和预算。

    什么时候用：用户说"行程安排不太合理""想加点景点""太累了，减少活动""重新排一下行程"

    参数：
    - reason: 回退原因（可选）
    """
    return _go_back(runtime, "itinerary_generation", reason)  # 直接回退


@tool  # 把下面的函数包成工具
def go_back_to_budget(  # 回到预算步
        reason: str = "用户需要重新计算预算",  # 回退原因
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> Command:  # 返回 Command
    """
    回到预算汇总步骤。保留行程，只清掉预算。

    什么时候用：用户说"预算超了""重新算一下费用""看看能不能便宜点"

    参数：
    - reason: 回退原因（可选）
    """
    return _go_back(runtime, "budget_summarization", reason)  # 直接回退


# ============== 查进度 ==============
@tool  # 把下面的函数包成工具
def check_current_progress(  # 查进度：只读状态，不改任何东西
        runtime: ToolRuntime = None  # 框架注入的运行时
) -> str:  # 返回一段文字给模型
    """
    查询当前规划进度，列出已完成和还没做的步骤。

    什么时候用：用户问"现在到哪一步了""还有几步""进度如何"
    """
    state = runtime.state  # 取当前状态
    current_step = state.get("current_step", "requirement_collection")  # 现在在哪一步

    try:  # 步骤名可能不认识
        current_index = ALL_STEPS.index(current_step)  # 算出是第几步
    except ValueError:  # 不认识
        app_logger.warning(f"未知的当前步骤: {current_step}")  # 记一条
        current_index = 0  # 按第一步算

    progress_lines = ["当前规划进度", ""]  # 进度文字的开头
    for i, step in enumerate(ALL_STEPS):  # 七步挨个看
        label = STEP_LABELS.get(step, step)  # 中文名
        if i < current_index:  # 在当前步之前
            progress_lines.append(f"  [{i + 1}] {label} - 已完成")  # 已完成
        elif i == current_index:  # 就是当前步
            progress_lines.append(f"  [{i + 1}] {label} - 当前步骤")  # 当前步骤
        else:  # 在当前步之后
            progress_lines.append(f"  [{i + 1}] {label} - 待完成")  # 待完成

    # 再列一下已经收集到的关键信息
    progress_lines.append("")
    progress_lines.append("已收集信息:")  # 下面列已收集的信息

    if state.get("user_requirement"):  # 有需求
        req = state["user_requirement"]  # 取需求
        progress_lines.append(f"  - 出发日期: {req.get('departure_date', '未设置')}")  # 出发日期
        progress_lines.append(f"  - 出行天数: {req.get('travel_days', '未设置')} 天")  # 天数
        # 人数
        progress_lines.append(f"  - 人数: {req.get('adult_count', 0)} 成人 + {req.get('children_count', 0)} 儿童")

    if state.get("selected_destination"):  # 有目的地
        progress_lines.append(f"  - 目的地: {state['selected_destination']}")  # 写上目的地

    if state.get("selected_transport"):  # 有交通方式
        transport_labels = {"flight": "航班", "train": "高铁", "driving": "自驾"}  # 交通方式的中文名
        progress_lines.append(  # 写上交通方式
            # 查不到中文名就用原值
            f"  - 交通: {transport_labels.get(state['selected_transport'], state['selected_transport'])}")

    if state.get("selected_accommodation_types"):  # 有住宿类型
        # 写上住宿类型
        progress_lines.append(f"  - 住宿: {', '.join(state['selected_accommodation_types'])}")

    if state.get("selected_food_types"):  # 有餐饮类型
        progress_lines.append(f"  - 餐饮: {', '.join(state['selected_food_types'])}")  # 写上餐饮类型

    # 记一条
    app_logger.info(f"进度查询完成: 当前步骤={current_step}, 进度={current_index + 1}/{len(ALL_STEPS)}")

    # 只读，不改状态，所以直接返回文字
    return "\n".join(progress_lines)


# 所有回退相关的工具，travel_agent 注册工具时用
ALL_ROLLBACK_TOOLS = [
    go_back_to_requirement,  # 回到需求步
    go_back_to_destination,  # 回到目的地步
    go_back_to_transport,  # 回到交通步
    go_back_to_accommodation,  # 回到住宿步
    go_back_to_food,  # 回到餐饮步
    go_back_to_itinerary,  # 回到行程步
    go_back_to_budget,  # 回到预算步
    check_current_progress,  # 查进度
]  # 工具列表写完了
