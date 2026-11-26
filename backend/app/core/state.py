"""
状态机里存的所有字段（TravelState）
用 TypedDict 声明字段类型，个别字段用 Annotated 挂上自己的合并规则
"""
from typing import Annotated, Literal, Optional  # Annotated 给字段挂合并规则；Literal 限定取值；Optional 表示可能是 None
from typing_extensions import TypedDict, NotRequired  # TypedDict 带类型的字典；NotRequired 表示这个键可以没有
from langchain.agents import AgentState  # Agent 自带的状态，消息列表 messages 就在里面

# ============== 枚举 ==============

PlanningStep = Literal[  # 七步的名字，状态机走到哪一步就是其中一个
    "requirement_collection",  # 需求收集
    "destination_recommendation",  # 目的地推荐
    "transport_planning",  # 交通规划
    "accommodation_planning",  # 住宿规划
    "food_planning",  # 餐饮规划
    "itinerary_generation",  # 行程生成
    "budget_summarization",  # 预算汇总（最后一步）
]  # 七步写完了

TravelStyle = Literal[  # 旅行风格的取值
    "relaxation",  # 休闲度假
    "culture",  # 文化探索
    "adventure",  # 户外冒险
    "food"  # 美食之旅
]  # 风格写完了

BudgetLevel = Literal[  # 预算档位的取值
    "economy",  # 经济型（< 3000元/人）
    "comfort",  # 舒适型（3000-8000元/人）
    "luxury"  # 豪华型（> 8000元/人）
]  # 档位写完了

TransportType = Literal[  # 交通方式的取值
    "flight",  # 航班
    "train",  # 高铁/火车
    "driving",  # 自驾
    "local"  # 本地游玩（出发地就是目的地，没有城际交通）
]  # 交通方式写完了

AccommodationType = Literal[  # 住宿类型的取值
    "any_hotel",  # 不限档位（表单传空数组，确认后用这个内部值）
    "star_hotel",  # 高端豪华酒店
    "comfort_hotel",  # 舒适型酒店
    "economy_hotel",  # 经济酒店
    "hostel",  # 民宿
    "youth_hostel"  # 青年旅社
]  # 住宿类型写完了

FoodType = Literal[  # 餐饮类型的取值
    "specialty",  # 特色美食
    "chain",  # 连锁快餐
    "local"  # 本地小吃
]  # 餐饮类型写完了


# ============== 用户需求 ==============

class CityStay(TypedDict):
    """一座目的地占用的行程天数；所有站相加等于 travel_days。"""
    city: str
    days: int


class UserRequirement(TypedDict):  # 用户需求：需求收集步填好，后面每一步都要读
    """用户的出行需求"""
    departure_city: str  # 出发城市
    destination: str  # 目的地
    departure_date: str  # 出发日期（YYYY-MM-DD）
    travel_days: int  # 玩几天
    adult_count: int  # 成人数
    children_count: int  # 儿童数
    budget_min: Optional[float]  # 预算下限
    budget_max: Optional[float]  # 预算上限
    budget_level: BudgetLevel  # 预算档位
    travel_styles: list[TravelStyle]  # 旅行风格（可多选）
    special_needs: Optional[str]  # 特殊需求
    # 表单上已经勾好的选项，跟需求一起存下来，后面的步骤就不用再问一遍
    transport_types: NotRequired[list[str]]  # 想坐什么 flight/train/driving
    food_preferences: NotRequired[list[str]]  # 想吃什么 specialty/chain/local
    accommodation_types: NotRequired[list[str]]  # 想住什么；空列表表示不限，另有 comfort/star/economy/hostel/youth
    city_stays: NotRequired[list[CityStay]]  # 用户指定的每站天数；空或缺省时按现有规则平均分配


# ============== 产出的结果 ==============

class ItineraryDay(TypedDict):  # 一天的行程（简单结构）
    """一天的行程"""
    day_number: int  # 第几天（从 1 开始）
    activities: list[str]  # 活动
    meals: list[str]  # 吃饭
    accommodation: str  # 住哪


class BudgetBreakdown(TypedDict):  # 预算明细，预算工具算好后写进来
    """预算明细"""
    transport: float  # 交通
    accommodation: float  # 住宿
    food: float  # 餐饮
    attractions: float  # 门票
    attractions_source: NotRequired[str]  # 门票钱是真实票价（"real"）还是估的（"estimated"）
    misc: float  # 其他
    total: float  # 合计


# ============== 自定义合并规则 ==============

CLEAR = "__CLEAR__"  # 清空标记：字段要真的清空时传它，传 None 只表示这次没改

def _keep_last_non_none(current, new):  # 合并规则：None 算没改，CLEAR 才清空，其余新值覆盖旧值
    """itinerary / itinerary_body / budget 这几个结果字段的合并规则：写 None 不会把旧值冲掉

    LangGraph 默认一个字段在同一步里只能写一次。一个步骤里有时好几个工具同时改它
    （一个写空值、一个写结果），默认规则会直接报错：
        InvalidUpdateError: At key 'budget': Can receive only one value per step
    换成这条规则以后，None 当作"没改"，不会把算好的结果冲掉。
    真要清空就写 CLEAR，这样"没改"和"清空"能分开。
    """
    if isinstance(new, str) and new == CLEAR:   # 明确要清空
        return None  # 收到清空标记才真的清空
    return current if new is None else new  # 传 None 就留旧值，免得被意外盖掉


def _last_write_wins(current, new):  # 合并规则：同一步写两次不报错，以后写的为准
    """current_step 的合并规则：同一步被写了好几次，就用最后写的那个

    默认规则下，两个工具同时推进步骤会直接报错：
        InvalidUpdateError: At key 'current_step': Can receive only one value per step
    改成这样以后不报错，按写入顺序取后一个。
    注意不能改成"取更靠后的那一步"：回退工具就是要往前写的，那样回退就失效了。

    这里不打日志：LangGraph 每次写 current_step 都会调这个函数，current 是存着的旧值，
    正常的"交通步 → 住宿步"也长成 current != new，分不出是不是并发。
    （以前在这里打过"并发写入"警告，结果每次正常推进都打两条——工具节点后面的路由会先预演一遍合并）
    """
    return current if new is None else new  # None 算没改，否则新值覆盖旧值


# ============== 主状态 ==============

class TravelState(AgentState):  # 整张状态表：每个会话一份，存在 checkpointer 里
    """
    旅行规划的全部状态

    继承 AgentState，自带 messages（对话消息列表）等通用字段
    """

    # ========== 流程 ==========
    current_step: NotRequired[Annotated[PlanningStep, _last_write_wins]]  # 现在在哪一步
    # 是不是"全程交给 AI 自动确认"。record_requirement_tool 按表单写进来，中间件按它渲染提示词
    auto_confirm: NotRequired[bool]

    # ========== 用户输入 ==========
    user_requirement: NotRequired[UserRequirement]  # 用户需求

    # ========== 用户选好的 ==========
    selected_destination: NotRequired[str]  # 选定的目的地
    selected_transport: NotRequired[TransportType]  # 选定的交通方式（混合交通时是主方式，真实方式以 leg_modes 为准）
    # 每一段用哪种交通方式：段名（"北京→上海"）→ train/flight/driving。
    # 没写的段继承 transport_types[0]；为空表示整趟只用一种方式（原来的行为）
    leg_modes: NotRequired[dict[str, str]]
    selected_accommodation_types: NotRequired[list[AccommodationType]]  # 选定的住宿类型
    selected_food_types: NotRequired[list[FoodType]]  # 选定的餐饮类型
    # 选好的每一段交通、每一城的酒店（给人看的文字）
    selected_transport_legs: NotRequired[list[str]]
    selected_hotels: NotRequired[list[str]]  # 选定的各站酒店文字
    # 每一段交通选了哪一班：段名（"北京→上海"）→ 车次文字。行程步写返程用
    leg_selections: NotRequired[dict[str, str]]
    # 当前行程每段高铁的站点/时间筛选；只随本会话 checkpoint 保存，不写长期记忆
    leg_search_preferences: NotRequired[dict[str, dict]]
    # 当前行程住宿重查条件。default 作用于全部城市，cities[城市] 可覆盖；只影响本次行程，
    # 不写长期记忆。字段包含 type/direction/price_min/price_max/star_min/star_max/excluded_names 等。
    accommodation_search_preferences: NotRequired[dict[str, dict]]
    # 回退重选前的已确认方案快照。新条件无结果时可据此恢复，避免回退时先把比较基线清掉。
    replan_backup: NotRequired[dict]

    # ========== 最终结果 ==========
    # 挂了上面的合并规则，同一步里有人写空值也不会把结果冲掉
    itinerary: NotRequired[Annotated[list[ItineraryDay], _keep_last_non_none]]
    itinerary_body: NotRequired[Annotated[list[dict], _keep_last_non_none]]  # 逐日行程结构，代码靠它拼正文；不传新值就保留
    # 第一次提交缺时段/太短时留下的底稿：模型只补交有问题的那几天，和它合并后再校验（省掉整份重写）
    itinerary_draft: NotRequired[list[dict]]
    budget: NotRequired[Annotated[BudgetBreakdown, _keep_last_non_none]]  # 预算明细，同样不传新值就保留

    # ========== 其他 ==========
    user_id: NotRequired[str]  # 用户 id
    # 这一轮前端带来的结构化表单（schemas.message.TripForm）；没带就是 None。record_requirement_tool 以它为准
    trip_form: NotRequired[Optional[dict]]

    # 和 leg_selections / selected_hotels 一起写：那两个存给人看的文字，这两个存纯数字给代码算预算。
    # 这样预算就不用从展示文字里抠价格（文案一改，抠价就悄悄失效了）
    leg_prices: NotRequired[dict[str, float]]  # 段名（"北京→天津"）→ 人均票价（元）
    stay_prices: NotRequired[dict[str, float]]  # 城市名 → 每晚房价（元）
    # 过了目的地步以后用户提到新城市、没说清楚是加进行程还是换掉：先记在这里，由代码问一句（destination_wish_service）
    pending_destination: NotRequired[Optional[dict]]  # {"cities": ["石家庄"]}
