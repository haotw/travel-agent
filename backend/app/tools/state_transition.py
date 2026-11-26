"""
推进步骤的工具：记录需求、选定目的地、选定餐饮。模型调一次，状态机就往前走一步

交通和住宿不在这里：那两步由代码查好候选，手动模式发卡片给用户选，自动模式由代码代选，
选完直接写状态（见 capabilities/ 下的几个 *_flow.py）。
行程和预算工具在 itinerary_tools.py，回退工具在 rollback_tools.py
"""
from datetime import datetime  # datetime：校验出发日期
from langchain.tools import tool, ToolRuntime  # tool 把函数包成工具；ToolRuntime 让工具读得到状态
from langchain_core.messages import ToolMessage  # 工具的回话，模型靠它知道结果
from langgraph.types import Command  # 工具通过返回 Command(update=…) 来改状态、推进步骤
from app.core.state import TravelState, UserRequirement  # 状态结构和需求结构，给类型提示用
from app.utils.logger import app_logger  # 全项目共用的日志对象
from typing import Optional  # Optional：这些参数可以不传

def _apply_trip_form(form: dict | None, args: dict) -> tuple[dict, dict]:  # 需求以表单为准：模型传的和表单不一样，就用表单的
    """前端表单（trip_form）里填了的项以表单为准，没填的（None、空字符串、空列表）用模型传的

    返回 (合并后的参数, 被表单改掉的项 {参数名: (模型传的, 表单的)})。
    以前没有结构化表单，只能从消息文字里解析"旅行天数：4天""我想去……旅行"去核对模型，现在前端直接把值传过来
    """
    if not form:  # 没有表单
        return args, {}  # 模型传什么就是什么，没有差异
    # 表单里有值就用表单的，否则用模型传的。下面两个空列表有明确含义：
    # city_stays=[] 是平均分配；accommodation_types=[] 是酒店不限档位。
    # 不能让模型把它们改成自己猜的城市天数或经济/高端酒店。
    authoritative_empty = {"city_stays", "accommodation_types"}
    merged = {
        k: (form[k] if k in form and (k in authoritative_empty or form.get(k) not in (None, "", [])) else v)
        for k, v in args.items()
    }
    return merged, {k: (args[k], merged[k]) for k in args if args[k] != merged[k]}  # 一并返回改了哪些，方便打日志


def _budget_level(budget_min: float, budget_max: float) -> str:  # 按人均预算算档位，这个规则全项目只有这一处
    """预算档位由代码按人均区间算：区间中点 <3000 经济、<8000 舒适、其余高端；上限是 0（表单「15000 以上」）时按下限算

    状态机记需求、快速通道同步进状态机都用这一个函数。以前快速通道自己按"上限"算，同一张 3000-8000 的表单，
    状态机记成舒适型，快速通道记成高端型
    """
    lo, hi = float(budget_min or 0), float(budget_max or 0)  # 防 None，统一转成小数
    mid = (lo + hi) / 2 if hi > 0 else lo  # 有上限就取中间值，没上限就用下限
    return "economy" if mid < 3000 else "comfort" if mid < 8000 else "luxury"  # 小于 3000 经济，小于 8000 舒适，其余豪华


def _refuse(runtime, text: str) -> Command:  # 拒绝工具调用：只回一句话，不改任何状态
    """不记录、不推进，只把原因告诉模型"""
    # 只写 messages：模型看到原因会自己改，状态机不动
    return Command(update={"messages": [ToolMessage(content=text, tool_call_id=runtime.tool_call_id)]})

# ============== 1. 记录需求 ==============

@tool  # 把下面的函数包成工具，模型能调
def record_requirement_tool(  # 需求步的推进工具：记下需求，进入目的地步
        # 出发城市（表单带了可以省略，以表单为准）
        departure_city: str = "",
        # 出发日期（表单带了可以省略）
        departure_date: str = "",
        # 玩几天（表单带了可以省略）
        travel_days: int = 0,
        # 预算下限（元/人）
        budget_min: float = 0,
        # 预算上限（元/人）
        budget_max: float = 0,
        # 旅行风格
        travel_styles: Optional[list[str]] = None,
        # 特殊需求（可选）
        special_needs: str = "",
        # 成人数（默认 1）
        adult_count: Optional[int] = 1,
        # 儿童数（12 岁以下）
        children_count: Optional[int] = 0,
        # 目的地（可选）
        destination: Optional[str] = None,
        # 表单勾了"全程交给 AI 自动确认"就传 True，没勾保持 False
        auto_confirm: bool = False,
        # 表单上勾的交通方式（可多选，可为空）
        transport_types: Optional[list[str]] = None,
        # 表单上勾的餐饮偏好（可多选，可为空）
        food_preferences: Optional[list[str]] = None,
        # 表单上勾的住宿档位（可多选，可为空）
        accommodation_types: Optional[list[str]] = None,
        # 用户指定的每站天数；空列表表示按现有规则平均分配
        city_stays: Optional[list[dict]] = None,

        runtime: ToolRuntime[None, TravelState] = None  # ToolRuntime 由框架注入，模型看不到这个参数
) -> Command:  # 返回 Command，直接改状态
    """
    记录用户的旅行需求，然后进入目的地推荐步骤。

    前端带了表单时，表单里已经填好的项可以不传（以表单为准）；聊天里提需求时再按参数收。

    参数说明：
    - departure_city: 出发城市（表单没带就必填）
    - destination: 目的地（可选）
    - departure_date: 出发日期，格式 YYYY-MM-DD，如 "2025-08-01"（表单没带就必填）
    - travel_days: 出行天数，如 5（表单没带就必填）
    - adult_count: 成人数量
    - children_count: 儿童数量（12 岁以下）
    - budget_min: 预算下限（元/人）
    - budget_max: 预算上限（元/人）
    - travel_styles: 旅行风格列表，可选值：["relaxation", "culture", "adventure", "food"]
    - special_needs: 特殊需求（可选），如 "需要无障碍设施"
    """
    travel_styles = list(travel_styles or [])  # 工具参数默认 None，统一成列表

    # 前端带了结构化表单就以表单为准。模型偶尔会读错（比如自己算出"多城至少 6 天"，把 4 天改成 6 天），
    # 天数一错，后面住宿、预算、行程全跟着错。没带表单（普通聊天里说的需求）就用模型传的
    _args, _changed = _apply_trip_form((runtime.state or {}).get("trip_form"), dict(
        # 把模型传的参数打包成字典，和表单比
        departure_city=departure_city, departure_date=departure_date, travel_days=travel_days,
        # 预算、风格等等
        budget_min=budget_min, budget_max=budget_max, travel_styles=travel_styles, special_needs=special_needs,
        # 人数、目的地、自动确认
        adult_count=adult_count, children_count=children_count, destination=destination, auto_confirm=auto_confirm,
        # 交通、餐饮、住宿
        transport_types=transport_types, food_preferences=food_preferences,
        accommodation_types=accommodation_types, city_stays=city_stays))
    if _changed:  # 表单和模型传的不一样
        app_logger.warning(f"⚠️ 需求以前端表单为准（模型传的 → 表单）：{_changed}")  # 记下来，排查模型填错时看
    # 下面几行把合并后的结果放回各个变量
    departure_city, departure_date, travel_days = _args["departure_city"], _args["departure_date"], _args["travel_days"]
    # 预算和风格
    budget_min, budget_max, travel_styles = _args["budget_min"], _args["budget_max"], _args["travel_styles"]
    # 特殊需求和人数
    special_needs, adult_count, children_count = _args["special_needs"], _args["adult_count"], _args["children_count"]
    # 目的地、自动确认、交通方式
    destination, auto_confirm, transport_types = _args["destination"], _args["auto_confirm"], _args["transport_types"]
    # 饮食和住宿偏好
    food_preferences, accommodation_types = _args["food_preferences"], _args["accommodation_types"]
    city_stays = _args["city_stays"]

    # 记一下这次记录的需求
    app_logger.info(f"记录用户需求: {departure_city} {departure_date}, {travel_days}天, 预算 {budget_min}-{budget_max}")

    # 出发城市必须有：每一段交通（去程、城际、返程）都是从它算出来的。
    # 交通步没有能补记出发城市的工具，所以缺了就得在这一步问清楚
    if not str(departure_city or "").strip():
        return _refuse(runtime, "❌ 还不知道从哪个城市出发，请先问用户出发城市，再记录需求")  # 出发城市是空的：拒绝，让模型先去问

    if not str(departure_date or "").strip():  # 日期还没定
        return _refuse(runtime, "❌ 还不知道出发日期，请先问用户具体日期（YYYY-MM-DD）再记录需求")

    if int(travel_days or 0) < 1:  # 天数还没定
        return _refuse(runtime, "❌ 还不知道要玩几天，请先问用户出行天数再记录需求")

    # 检查日期格式
    try:
        _dep_day = datetime.strptime(departure_date, "%Y-%m-%d").date()  # 解析日期，格式不对会报错
    except ValueError:  # 格式不对走这里
        return _refuse(runtime, "❌ 日期格式错误，请使用 YYYY-MM-DD 格式，如 2025-08-01")  # 拒绝，告诉模型正确格式
    # 已经过去的日期在这里就拦住：日期写进状态以后，后面每一段都按它去查。
    # 高铁那边有日期检查，航班和酒店没有，查回来的可能是过期数据，还会被当成实时结果给用户选
    if _dep_day < datetime.now().date():
        # 出发日期已经过了：拒绝，让模型去问用户
        return _refuse(runtime, f"❌ 出发日期 {departure_date} 已经过去了，请先和用户确认出发日期（今天或之后）再记录")

    # 至少玩 1 天（快速通道也是这么要求的）。天数是 0 的话，住宿、车票日期、预算全都算不出来
    if int(travel_days or 0) < 1:
        # 天数不合法：拒绝
        return _refuse(runtime, f"❌ 旅行天数 {travel_days} 不合法，请先和用户确认要玩几天（至少 1 天）再记录")

    # 人数由代码兜底：参数声明允许 null，模型没问到人数时会传 null。以前 null 原样存进状态，下面拼回执的
    # adult_count + children_count 就抛 TypeError；人数为 0 时，预算工具按人数做除法也会出错。至少 1 个成人
    adult_count = max(int(adult_count or 0), 1)
    children_count = max(int(children_count or 0), 0)  # 儿童数不能小于 0

    # 预算档位由代码按区间算，不让模型填。上限是 0（表单「15000 以上」，没有上限）时按下限算，
    # 以前按 (15000 + 0) / 2 = 7500 算成了舒适型
    budget_level = _budget_level(budget_min, budget_max)

    requirement = UserRequirement(  # 打包成需求字典
        departure_city=departure_city,  # 出发城市
        destination=destination,  # 目的地，可以先空着
        departure_date=departure_date,  # 出发日期
        travel_days=travel_days,  # 天数
        adult_count=adult_count,  # 成人数
        children_count=children_count,  # 儿童数
        budget_min=budget_min,  # 预算下限
        budget_max=budget_max,  # 预算上限
        budget_level=budget_level,  # 预算档位，上面算好的
        travel_styles=travel_styles,  # 旅行风格
        special_needs=special_needs if special_needs else None,  # 特殊需求，空字符串统一成 None
        # 表单上勾好的选项一起存，后面的步骤看到已经选过就不再问
        transport_types=transport_types or [],
        food_preferences=food_preferences or [],  # 饮食偏好，没填就是空列表
        accommodation_types=accommodation_types or [],  # 住宿类型，没填就是空列表
        city_stays=city_stays or [],  # 用户没填写就留空，后面的统一日期算法会平均分配
    )  # 需求打包完了

    app_logger.info(  # 把几个预选项也记一下
        f"需求预选项: auto_confirm={auto_confirm} "  # 是否自动确认
        f"transport={transport_types} food={food_preferences} hotel={accommodation_types}"  # 交通、餐饮、住宿的预选
    )  # 日志写完了

    return Command(update={  # 工具的关键：返回 Command，把改动写进状态
        "messages": [  # 先给模型回话
            ToolMessage(  # 工具的回话消息
                content=f"需求已记录！\n"  # 告诉模型需求记好了
                        f"出发日期：{departure_date}\n"  # 出发日期
                        f"{travel_days} 天 | {adult_count + children_count} 人\n"  # 天数和人数
                        f"预算：{budget_min}-{budget_max} 元/人（{budget_level}级）\n"  # 预算和档位
                        f"风格：{', '.join(travel_styles)}",  # 旅行风格
                tool_call_id=runtime.tool_call_id  # 必须带上 tool_call_id，模型才对得上这是哪次调用的结果
            )  # 回话写完了
        ],  # 消息列表写完了
        "user_requirement": requirement,  # 把需求写进状态，后面每一步都读它
        "trip_form": None,  # 表单已经用掉了，清掉，避免改需求时被旧表单覆盖
        # 确认模式写进状态，中间件、编排层都读这一份
        "auto_confirm": auto_confirm,
        "current_step": "destination_recommendation"  # 进入第 2 步
    })  # 状态更新写完了

# ============== 2. 选定目的地 ==============

@tool  # 把下面的函数包成工具，模型能调
def select_destination_tool(  # 目的地步的推进工具：确认目的地，进入交通步
        destination: str,  # 模型传的目的地
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> Command:  # 返回 Command，直接改状态
    """
    记录用户确定的目的地，然后进入交通规划步骤。

    参数说明：
    - destination: 目的地名称。单目的地如 "西安"；多目的地按游览顺序用顿号连接，
      如 "杭州、深圳"（多城串联时**必须传完整城市串**，只传第一个城市会导致丢城）
    """

    app_logger.info(f"用户选择目的地: {destination}")  # 记一下选了什么

    # 目的地是空的就不推进：交通段和住宿站都是按它算的，空着进下一步什么都查不了
    if not str(destination or "").strip():
        return _refuse(runtime, "❌ 目的地是空的，请先和用户确定目的地再调用本工具")  # 目的地是空的：拒绝

    # 多城天数不够就不让确认。以前到第 6 步提交行程才拦，用户已经把交通、住宿都选完了
    from app.core.trip_schedule import day_floor
    # 取需求，runtime 为空时给空字典
    _req = (runtime.state or {}).get("user_requirement") or {} if runtime is not None else {}
    _cities, _need = day_floor(str(_req.get("departure_city") or ""), destination)  # 算目的地城市和天数下限
    _days = int(_req.get("travel_days") or 0)  # 现在的天数
    if _need and _days < _need:  # 天数不够
        return _refuse(runtime, (  # 拒绝确认，状态不动
            # 说清楚差多少
            f"❌ {len(_cities)} 个目的地至少需要 {_need} 天，用户现在是 {_days} 天，目的地先不确认。"
            # 告诉模型该让用户做什么
            f"请用户决定：加天数（请用户直接说\"改成 N 天\"，系统会自动改好），或者减少目的地后再调用本工具。"))

    return Command(update={  # 通过检查，改状态
        "messages": [  # 先给模型回话
            ToolMessage(  # 工具的回话消息
                content=f"目的地已确认：{destination}",  # 告诉模型目的地确认了
                tool_call_id=runtime.tool_call_id  # 对应这次工具调用
            )  # 回话写完了
        ],  # 消息列表写完了
        "selected_destination": destination,  # 把目的地写进状态
        "current_step": "transport_planning"  # 进入第 3 步
    })  # 状态更新写完了


# ============== 5. 选定餐饮偏好 ==============

@tool  # 把下面的函数包成工具
def select_food_tool(  # 餐饮步的推进工具：确认餐饮类型，进入行程步
        food_types: list[str],  # 可多选
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> Command:  # 返回 Command，直接改状态
    """
    记录用户选择的餐饮偏好（可多选），然后进入行程生成步骤。

    参数说明：
    - food_types: 餐饮类型列表，可选值：["specialty", "chain", "local"]
    """

    app_logger.info(f"用户选择餐饮类型: {food_types}")  # 记一下选了什么

    valid_types = {"specialty", "chain", "local"}  # 只认这三种
    if not all(t in valid_types for t in food_types):  # 有不认识的类型
        return _refuse(runtime, f"❌ 餐饮类型无效，请从以下选择：{', '.join(valid_types)}")  # 拒绝，并告诉模型可选的值

    type_labels = {  # 类型对应的中文说法
        "specialty": "🍽️ 特色美食",  # 特色美食
        "chain": "🍔 连锁快餐",  # 连锁快餐
        "local": "🥘 本地小吃"  # 本地小吃
    }  # 字典写完了

    selected_labels = [type_labels[t] for t in food_types]  # 把选中的类型都翻成中文

    return Command(update={  # 通过检查，改状态
        "messages": [  # 先给模型回话
            ToolMessage(  # 工具的回话消息
                content=f"餐饮偏好已确认：{', '.join(selected_labels)}",  # 告诉模型餐饮确认了
                tool_call_id=runtime.tool_call_id  # 对应这次工具调用
            )  # 回话写完了
        ],  # 消息列表写完了
        "selected_food_types": food_types,  # 把餐饮类型写进状态
        "current_step": "itinerary_generation"  # 进入第 6 步
    })  # 状态更新写完了
