"""离线跑通整条规划链路：假模型 + 内存 checkpointer/store + 假 MCP 工具，不连数据库、不用真实 key、不联网

能跑的是 execute_turn 这一整轮（中间件裁工具 → 模型 → ToolNode 执行工具 → 后处理 → 推给前端的事件），
模型的回复按场景脚本写死，所以每次结果都一样，适合改代码前后各跑一遍做对照。

用法（项目根目录下）：
    python tests/offline/run_offline.py                 # 跑全部场景
    python tests/offline/run_offline.py train_auto      # 只跑某几个
结果写到 tests/offline/offline_result.json；改代码前先跑一份存起来，改完再跑一份对比

✓ 只说明这个场景没抛异常；后面带"内容检查 N 项通过"的，回复内容也查过了（检查写在 CHECKS 里）
"""
import asyncio, json, os, sys, warnings
from datetime import date, timedelta
from pathlib import Path
warnings.filterwarnings("ignore")
os.environ["LANGSMITH_TRACING"] = "false"      # 假数据不往 LangSmith 上报
PROJ = os.environ.get("PROJ") or str(Path(__file__).resolve().parents[2])
sys.path.insert(0, PROJ); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); os.chdir(PROJ)
import logging; logging.disable(logging.CRITICAL)
from fake_llm import ScriptedLLM
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from loguru import logger; logger.remove()

TODAY = date.today()
D = lambda n: (TODAY + timedelta(days=n)).isoformat()
CALLS: list = []          # 假 MCP 工具收到的入参
FAIL: dict = {}           # 场景里用来制造失败：{"train_empty": {"上海→北京"}, "drive_fail": {...}, "weather_raise": True}

def _train_text(frm, to):
    if f"{frm}→{to}" in FAIL.get("train_empty", set()):
        return "没有查询到相关车次信息"
    out = []
    for code, dep, arr, dur, p2 in (("G1", "09:00", "13:28", "04:28", 553), ("G3", "07:00", "12:30", "05:30", 520),
                                    ("G5", "14:00", "18:20", "04:20", 600)):
        out.append(f"{code} {frm}南(telecode:AAA) -> {to}虹桥(telecode:BBB) {dep} -> {arr} 历时：{dur}\n"
                   f"- 一等座: 有票 {p2 * 1.7:.1f}元\n- 二等座: 有票 {p2:.1f}元")
    return "\n".join(out)

async def get_tickets(**kw):
    CALLS.append(("get-tickets", dict(kw)))
    return _train_text(kw.get("fromStation"), kw.get("toStation"))

# 下面三个假工具的返回格式照着真实样本写（tests/fixtures/mcp_samples/）：飞常准是"前缀 + Python 字典文字"，
# 高德驾车是 JSON、没有过路费。以前假数据是随手写的 JSON（还带着时刻表里根本没有的 Price），
# 解析器按真实格式收紧以后，假数据也得跟真的一样，不然离线测的是一个不存在的接口
async def search_flights(**kw):
    CALLS.append(("searchFlightsByDepArr", dict(kw)))
    n = int(FAIL.get("flight_many", 2))
    data = [{"FlightNo": f"CA{1500 + i}", "FlightDeptimePlanDate": f"{kw.get('date')} {8 + i % 12:02d}:00:00",
             "FlightArrtimePlanDate": f"{kw.get('date')} {10 + i % 12:02d}:10:00", "FlightCompany": "中国国际航空股份有限公司",
             "FlightDepAirport": "北京首都", "FlightArrAirport": "上海虹桥", "OntimeRate": "90%", "ShareFlag": "0"}
            for i in range(n)]
    return "Flight search results: " + repr({"code": 200, "message": "Success", "data": data})

async def flight_price(**kw):
    CALLS.append(("getFlightPriceByCities", dict(kw)))
    n = int(FAIL.get("flight_many", 2))
    data = [{"flightno": f"CA{1500 + i}", "cabins": [{"cabinclass": "C", "price": 3000},
                                                    {"cabinclass": "Y", "price": 900 + i * 10}]} for i in range(n)]
    return "Flight prices: " + repr({"code": 200, "message": "Success", "data": data})

async def driving(**kw):
    CALLS.append(("maps_direction_driving", dict(kw)))
    if kw.get("destination") in FAIL.get("drive_fail", set()):
        raise RuntimeError("高德超时")
    return json.dumps({"origin": kw.get("origin"), "destination": kw.get("destination"),
                       "paths": [{"path": "", "distance": "1213000", "duration": "43200",
                                  "steps": [{"instruction": "沿京沪高速行驶"}]}]}, ensure_ascii=False)

async def weather(**kw):
    CALLS.append(("get_weather_forecast", dict(kw)))
    casts = [{"date": D(i), "dayweather": "晴", "nightweather": "多云", "daytemp": str(18 - i), "nighttemp": str(8 - i),
              "daywind": "北", "daypower": "3"} for i in range(4)]
    return json.dumps({"city": kw.get("city"), "casts": casts}, ensure_ascii=False)

def _tool(fn, name, props, required):
    return StructuredTool(name=name, description=name, coroutine=fn,
                          args_schema={"type": "object", "properties": {k: {"type": "string"} for k in props},
                                       "required": required})

TOOLS = [
    _tool(get_tickets, "get-tickets", ["date", "fromStation", "toStation"], ["date", "fromStation", "toStation"]),
    _tool(search_flights, "searchFlightsByDepArr", ["date", "dep", "arr"], ["date", "dep", "arr"]),
    _tool(flight_price, "getFlightPriceByCities", ["dep_city", "arr_city", "dep_date"], ["dep_city", "arr_city", "dep_date"]),
    _tool(driving, "maps_direction_driving", ["origin", "destination"], ["origin", "destination"]),
    _tool(weather, "get_weather_forecast", ["city"], ["city"]),
]

class FakeMCP:
    async def get_tools(self):
        if FAIL.get("mcp_down"):
            raise RuntimeError("所有 MCP 服务均不可用")
        return TOOLS

LLM = ScriptedLLM(script=[])
SAVER, STORE = InMemorySaver(), InMemoryStore()

class _Mem:
    async def format_memory_for_prompt(self, uid): return ""

def patch():
    import app.tools.mcp_tools as mt, app.agents.handoffs.travel_agent as ta, app.core.middleware as mw
    import app.services.chat_stream_executor as ex, app.services.weather_reply as wr
    async def _mcp(*a, **k): return FakeMCP()
    async def _cp(): return SAVER
    async def _st(): return STORE
    async def _mem(): return _Mem()
    mt.get_mcp_client = _mcp; ta.get_checkpointer = _cp; ta.get_store = _st
    ta.get_llm = lambda: LLM; ex.get_llm = lambda: LLM; wr.get_llm = lambda: LLM; mw.get_user_memory_service = _mem
    import app.services.itinerary_render as ir
    ir._RENDER_CPS = 0      # 离线不控速：正文一次发完，不然每个场景都要等它"打字"

class Stream:
    def __init__(self): self.events = []
    def push(self, e): self.events.append(e)
    def summary(self):
        text = "".join(str(e["content"]) for e in self.events if e["role"] == "assistant")
        return {"roles": sorted({e["role"] for e in self.events}),
                "skill_ui": [e["content"]["skill_name"] for e in self.events if e["role"] == "skill_ui"],
                "pushed_text": text}

REQ = lambda **kw: {"departure_city": "北京", "destination": "上海", "departure_date": D(10), "travel_days": 3,
                    "adult_count": 2, "children_count": 0, "budget_min": 2000, "budget_max": 6000,
                    "budget_level": "comfort", "travel_styles": ["culture"], "special_needs": None,
                    "transport_types": [], "food_preferences": ["specialty"], "accommodation_types": ["economy_hotel"], **kw}

async def seed(conv, values):
    from app.agents.handoffs.travel_agent import create_travel_agent
    agent = await create_travel_agent()
    cfg = {"configurable": {"thread_id": conv}}
    await agent.aupdate_state(cfg, {"messages": [HumanMessage(content="（历史）"), AIMessage(content="（历史回复）")], **values},
                              as_node="model")
    return agent, cfg

async def turn(conv, content, script, values=None, planning=True, form=None):
    from app.services.chat_stream_executor import execute_turn
    if values is not None:
        await seed(conv, values)
    LLM.script[:] = script; CALLS.clear(); LLM.calls.clear()
    st = Stream()
    try:
        text, step, itinerary_ready, body = await execute_turn("u1", conv, content, planning, st, form=form)
        err = None
    except Exception as e:
        text, step, itinerary_ready, body, err = None, None, None, None, f"{type(e).__name__}: {e}"
    from app.agents.handoffs.travel_agent import create_travel_agent
    snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
    v = snap.values
    return {"error": err, "text": text, "step": step, "itinerary_ready": itinerary_ready, **st.summary(),
            "state_step": v.get("current_step"), "legs": v.get("selected_transport_legs"),
            "req": {k: (v.get("user_requirement") or {}).get(k) for k in ("travel_days", "destination", "adult_count")},
            "transport": (v.get("user_requirement") or {}).get("transport_types"),
            "accom_prefs": v.get("accommodation_search_preferences"),
            "leg_prices": v.get("leg_prices"), "hotels": v.get("selected_hotels"),
            "tool_calls": [c for c in CALLS],
            "llm_tools": [(sorted(c["tools"] or []), c["tool_choice"]) for c in LLM.calls],
            "tool_msgs": [str(m.content)[:300] for m in v.get("messages", []) if m.type == "tool"][-3:]}

MULTI_REPLY = ("您计划从北京出发，依次游玩上海和天津。\n\n"
               "### 上海\n上海是海派文化的代表。11 月平均气温 12~19℃，适合出游。\n"
               "- 外滩：万国建筑群，夜景最佳\n- 豫园：明代园林，周边有南翔小笼\n\n"
               "### 天津\n天津有\"万国建筑博览馆\"之称。\n- 五大道：两千多栋小洋楼\n- 古文化街：泥人张、杨柳青年画\n\n"
               "两座城高铁半小时到一小时，衔接方便。\n\n"
               "请问是否按『北京 → 上海 → 天津 → 北京』的顺序游玩？")

def tc(name, args, i="c1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": i}])

TRANSPORT = lambda **kw: {"current_step": "transport_planning", "selected_destination": "上海",
                          "user_requirement": REQ(**kw.pop("req", {})), "auto_confirm": False, **kw}

DAYS = [{"day": d, "city": "上海",
         "morning": [f"09:00 外滩万国建筑群漫步，第{d}天看黄浦江两岸风光，约2小时"],
         "noon": [f"12:00 南京路「沈大成」本帮点心，第{d}天人均约60元"],
         "afternoon": [f"14:00 豫园与城隍庙游览，第{d}天建议停留3小时，门票40元"],
         "evening": [f"18:00 新天地晚餐散步，第{d}天人均约150元" + ("，饭后乘 G2 返程回北京" if d == 3 else "")],
         "tips": [f"第{d}天地铁出行最方便，热门景点建议提前在官方小程序预约"]} for d in (1, 2, 3)]

def _last_day(**slots):
    """DAYS 的前两天 + 改过的第 3 天（末日）"""
    return [*DAYS[:2], {**DAYS[2], **slots}]

# 末日返程两种情况（都来自真实日志里那一类行程）：
#   早上的车：返程写在上午，中午以后空着——以前会被补上"商圈午餐""特色展馆"，晚上再补一条返程
#   晚上的车，但没写"返程"两个字（"乘 G2 回北京"）：以前认不出，晚上多出第二条返程
ITIN_RETURN = lambda days, back: {
    "current_step": "itinerary_generation", "selected_destination": "上海", "user_requirement": REQ(transport_types=["train"]),
    "auto_confirm": True, "selected_transport": "train", "selected_accommodation_types": ["economy_hotel"],
    "selected_food_types": ["specialty"],
    "selected_transport_legs": ["北京→上海 G1 09:00-13:28 二等座553元", f"上海→北京 {back}"],
    "leg_selections": {"北京→上海": "G1 09:00-13:28 二等座553元", "上海→北京": back},
    "leg_prices": {"北京→上海": 553.0, "上海→北京": 553.0}, "selected_hotels": ["上海（x）：如家，300元/晚"],
    "stay_prices": {"上海": 300.0}}

SCENARIOS = {
    # 交通卡片：手动下发 / 自动代选 / 自动代选凑不齐 / 航班 / 自驾
    "train_manual": lambda: turn("t1", "继续", [AIMessage(content="好的，下面为您查询高铁班次。")], TRANSPORT(req={"transport_types": ["train"]})),
    "train_auto": lambda: turn("t2", "继续", [AIMessage(content="我来为您挑选高铁。")], TRANSPORT(req={"transport_types": ["train"]}, auto_confirm=True)),
    "train_auto_partial": lambda: (FAIL.update(train_empty={"上海→北京"}),
                                   turn("t3", "继续", [AIMessage(content="已为您选好 G1 和 G2。")], TRANSPORT(req={"transport_types": ["train"]}, auto_confirm=True)))[1],
    "flight_auto": lambda: turn("t4", "继续", [AIMessage(content="航班如下")], TRANSPORT(req={"transport_types": ["flight"]}, auto_confirm=True)),
    "driving_auto": lambda: turn("t5", "继续", [AIMessage(content="自驾路线如下")], TRANSPORT(req={"transport_types": ["driving"]}, auto_confirm=True)),
    "driving_manual": lambda: (FAIL.update(drive_fail={"116.407,39.904"}),
                               turn("t6", "继续", [AIMessage(content="路线如下")], TRANSPORT(req={"transport_types": ["driving"]})))[1],
    # 回退：交通步说"换个目的地"、预算步说"重新算预算"
    "go_back_destination": lambda: turn("t25", "换个目的地吧", [tc("go_back_to_destination", {"reason": "用户想换目的地"}),
                                                          AIMessage(content="好的，我们重新挑目的地。")], TRANSPORT(req={"transport_types": ["train"]})),
    # 第 25 轮：上海、天津做到预算步，用户说换成福州和厦门。回退以后需求里的旧目的地也要换掉，
    #   以前回复里补的是上海、天津的天气。第 26 轮起这句话由代码在模型跑之前处理（说清楚了是换），模型直接在目的地步介绍
    "go_back_destination_named": lambda: turn("t40", "我想换地方了，想去福州和厦门", [
        AIMessage(content="好的，改去福州和厦门。\n\n### 福州\n福州是有福之州，三坊七巷值得慢慢逛。\n\n### 厦门\n厦门的鼓浪屿和环岛路最出名。")],
        {"current_step": "budget_summarization", "selected_destination": "上海、天津",
         "user_requirement": REQ(destination="上海、天津", travel_days=4), "itinerary": [{"day_number": 1}]}),
    # 已经在目的地步，用户又改主意想去石家庄：需求里的目的地由代码改好，按进入目的地步补石家庄的天气
    "destination_wish_change": lambda: turn("t41", "我想换地方了，想去石家庄", [
        AIMessage(content="好的，改去石家庄。\n\n### 石家庄\n石家庄是河北省会，正定古城和赵州桥值得一去。")],
        {"current_step": "destination_recommendation", "user_requirement": REQ(destination="福州、厦门", travel_days=4)}),
    # 第 26 轮：上海、天津做到预算步，用户说"我想去河北石家庄玩了"，没说加还是换：代码问一句，模型不跑、行程不动
    "destination_add_ask": lambda: turn("t42", "我想去河北石家庄玩了", [],
        {"current_step": "budget_summarization", "selected_destination": "上海、天津",
         "user_requirement": REQ(destination="上海、天津", travel_days=4), "itinerary": [{"day_number": 1}]}),
    # 接着回"增加到整个行程"：回到目的地步，三座城，代码写天数提醒（3 座城至少 6 天）
    "destination_add_answer": lambda: turn("t43", "增加到整个行程", [
        AIMessage(content="好的，三座城市一起玩。\n\n### 上海\n外滩和豫园值得一去。\n\n### 天津\n五大道和海河夜景很有味道。"
                          "\n\n### 石家庄\n正定古城和赵州桥是重点。")],
        {"current_step": "budget_summarization", "selected_destination": "上海、天津", "pending_destination": {"cities": ["石家庄"]},
         "user_requirement": REQ(destination="上海、天津", travel_days=4), "itinerary": [{"day_number": 1}]}),
    "go_back_budget": lambda: turn("t26", "预算太高了，重新算一下预算", [tc("go_back_to_budget", {"reason": "预算太高"}), AIMessage(content="好的。")],
        {"current_step": "budget_summarization", "selected_destination": "上海", "user_requirement": REQ(),
         "auto_confirm": True, "selected_transport": "train", "itinerary": [{"day_number": 1}], "budget": {"total": 100}}),
    # 表单没勾交通方式：12306 工具不给模型，这时也走高铁卡片
    "no_type_transport": lambda: turn("t20", "继续", [AIMessage(content="下面为您安排交通。")], TRANSPORT()),
    # 直查通道（闲聊里问车次，不走状态机）：正常日期 / 已经过去的完整日期
    "direct_query": lambda: turn("t21", f"查一下{D(10)}北京到上海的高铁", [], None, planning=False),
    "direct_query_past": lambda: turn("t22", "查一下2025-01-05北京到上海的高铁", [], None, planning=False),
    # 表单没选住宿档位、酒店服务不可用时用户打字"按推荐来"，下一轮再说一句（以前第二轮会因缺 selected_accommodation_types 报错）
    "hotel_typed_no_types": lambda: _two_turns("t24", "按推荐来", "继续",
        {"current_step": "accommodation_planning", "selected_destination": "上海", "user_requirement": REQ(accommodation_types=[]),
         "auto_confirm": False, "selected_transport": "train"}),
    # 住宿卡片模式下用户直接打字"按推荐来"
    "hotel_typed_choice": lambda: turn("t23", "按推荐来", [AIMessage(content="好的")],
        {"current_step": "accommodation_planning", "selected_destination": "上海", "user_requirement": REQ(),
         "auto_confirm": False, "selected_transport": "train"}),
    # 表单勾了认不出来的交通方式（"大巴"）：也按高铁发卡片，不会让模型自己去查
    "unknown_type_transport": lambda: turn("t8", "继续", [AIMessage(content="下面为您安排交通。")],
                                           TRANSPORT(req={"transport_types": ["大巴"]})),
    # 需求轮推进到目的地步：模型自写天气要被剔除、代码补天气块；同一轮两段共用模板句（考重述折叠误删）
    "destination": lambda: turn("t9", "北京出发去上海，3天2人", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 3, "budget_min": 2000,
                                       "budget_max": 6000, "travel_styles": ["culture"], "destination": "上海、苏州", "adult_count": 2}),
        AIMessage(content="为您推荐以下两座城市：\n\n**上海**：外滩、豫园和武康路，海派风情浓厚，非常适合喜欢文化探索的您慢慢逛上两三天。\n\n"
                          "**苏州**：拙政园、平江路和山塘街，园林精致，同样非常适合喜欢文化探索的您慢慢逛上两三天。\n\n"
                          "上海近期气温 8~18°C，天气晴好。\n\n请问您更想去哪一座？")],
        {"current_step": "requirement_collection"}),
    # 新会话第一句就把表单发过来（最常见的入口）：会话里还没有任何状态
    "destination_first_turn": lambda: turn("t13", "北京出发去上海，3天2人", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 3, "budget_min": 2000,
                                       "budget_max": 6000, "travel_styles": ["culture"], "destination": "上海", "adult_count": 2}),
        AIMessage(content="为您推荐上海：外滩、豫园和武康路，海派风情浓厚。\n\n上海近期气温 8~18°C，天气晴好，很适合出游。\n\n请问是否确认选择上海？")]),
    "destination_mcp_down": lambda: (FAIL.update(weather_tools_raise=True),
                                     turn("t10", "北京出发去上海，3天2人", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 3, "budget_min": 2000,
                                       "budget_max": 6000, "travel_styles": ["culture"], "destination": "上海", "adult_count": 2}),
        AIMessage(content="推荐上海。")], {"current_step": "requirement_collection"}))[1],
    # 行程步：提交结构 → 代码渲染正文 + 预算
    # 第 26 轮起条目少于 50 字，本轮第一次提交会被退回重写；假模型照原样再交一次，第二次照收
    "itinerary": lambda: turn("t11", "满意", [*[tc("submit_itinerary_body_tool", {"days": DAYS})] * 2, AIMessage(content="已为您生成行程。")],
        {"current_step": "itinerary_generation", "selected_destination": "上海", "user_requirement": REQ(transport_types=["train"]),
         "auto_confirm": True, "selected_transport": "train", "selected_accommodation_types": ["economy_hotel"],
         "selected_food_types": ["specialty"], "selected_transport_legs": ["北京→上海 G1 09:00-13:28 二等座553元", "上海→北京 实时班次暂不可用（可现场购票/改期）"],
         "leg_prices": {"北京→上海": 553.0}, "selected_hotels": ["上海（x）：如家，300元/晚"], "stay_prices": {"上海": 300.0}}),
    # 住宿卡片：自动代选 / 手动下发（假 MCP 里没有酒店工具 → 品牌候选）
    "hotel_auto": lambda: turn("t14", "继续", [AIMessage(content="住宿如下")],
        {"current_step": "accommodation_planning", "selected_destination": "上海、苏州", "user_requirement": REQ(travel_days=4, destination="上海、苏州"),
         "auto_confirm": True, "selected_transport": "train"}),
    "hotel_manual": lambda: turn("t15", "继续", [AIMessage(content="住宿如下")],
        {"current_step": "accommodation_planning", "selected_destination": "上海、苏州", "user_requirement": REQ(travel_days=4, destination="上海、苏州"),
         "auto_confirm": False, "selected_transport": "train"}),
    # 手动确认轮（用户回"确认"）：交通步没有 select 工具，也不应该强推任何工具
    "train_confirm_turn": lambda: turn("t16", "确认", [AIMessage(content="好的")], TRANSPORT(req={"transport_types": ["train"]})),
    "flight_manual_llm_tools": lambda: turn("t17", "继续", [AIMessage(content="航班如下")], TRANSPORT(req={"transport_types": ["flight"]})),
    "zero_leg": lambda: turn("t18", "继续", [AIMessage(content="本地玩")], {**TRANSPORT(req={"transport_types": ["train"], "departure_city": "上海"})}),
    # 多城天数不够时，模型正文写满 N 天也不能推进
    "multi_city_floor": lambda: turn("t12", "好的", [AIMessage(content="第1天 上海\n第2天 苏州\n第3天 杭州\n第4天 返程")],
        {"current_step": "itinerary_generation", "selected_destination": "上海、苏州、杭州", "user_requirement": REQ(travel_days=4),
         "auto_confirm": True, "selected_transport": "train", "selected_accommodation_types": ["economy_hotel"], "selected_food_types": ["specialty"]}),
    # 千问把自带的工具调用格式写进了正文。假模型按 4 字一块发，✿FUNCTION✿ 会被切成好几块——
    #   以前按块判断的清理规则就栽在这上面。标记和参数行要清掉，前面那句和 ✿RETURN✿ 后面的正式回答要留着
    # 第 24 轮起交通日按班次时刻排：第 1 天 09:00-13:28 在车上，模型写的 09:00、12:00 两条会被删，中午空了；
    #   第一次提交缺时段先退回模型补，假模型照原样再交一次，第二次由代码补。所以这两个场景都交两次
    "itinerary_return_morning": lambda: turn("t29", "满意", [
        *[tc("submit_itinerary_body_tool", {"days": _last_day(
            morning=["10:05 上海虹桥站乘 G2 回北京，提前 40 分钟到站安检取票"], noon=[], afternoon=[], evening=[])})] * 2,
        AIMessage(content="好的。")], ITIN_RETURN([], "G2 10:05-14:33 二等座553元")),
    "itinerary_return_evening_unmarked": lambda: turn("t30", "满意", [
        *[tc("submit_itinerary_body_tool", {"days": _last_day(
            noon=[], afternoon=[], evening=["18:30 上海虹桥站乘 G2 回北京，车上可买简餐，23:00 前到家"])})] * 2,
        AIMessage(content="好的。")], ITIN_RETURN([], "G2 18:30-23:00 二等座553元")),
    "leak_scrub": lambda: turn("t27", "我想出去玩几天", [AIMessage(content=(
        "好的，我来帮您规划。\n✿FUNCTION✿: query_destination_info\n"
        "✿ARGS✿: {\"destination\": \"杭州\"}\n✿RETURN✿: 请问您打算从哪里出发、玩几天？"))],
        {"current_step": "requirement_collection"}),
    # 目的地步的追问轮：用户已经在这一步，又问了句天气。模型写的气温删掉，补代码查的天气（以前前端一个字都收不到）
    "destination_followup": lambda: turn("t28", "上海那边冷不冷？", [AIMessage(content=(
        "上海 11 月白天 15℃ 左右，早晚偏凉，建议带件外套。"))],
        {"current_step": "destination_recommendation", "selected_destination": "上海", "user_requirement": REQ()}),
    # 追问轮问的不是天气：模型的话原样留着，不再追加一大块天气
    "destination_followup_other": lambda: turn("t31", "上海和苏州哪个更适合带老人？", [AIMessage(content=(
        "上海交通方便、景点集中，更适合带老人；苏州园林多台阶，需要多留休息时间。"))],
        {"current_step": "destination_recommendation", "selected_destination": "上海", "user_requirement": REQ()}),
    # 第 12 轮：北京出发去上海、天津。4 天正好够（2 城 × 2），不该出现天数提醒；介绍里夹了一句气温，
    #   以前整段介绍被删。天气要放进各城自己的介绍里，不能再接一遍"### 上海"
    "destination_multi_city": lambda: turn("t32", "北京出发去上海、天津，4天2人", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 4, "budget_min": 3000,
                                       "budget_max": 8000, "travel_styles": ["food", "culture"], "destination": "上海、天津",
                                       "adult_count": 2}),
        AIMessage(content=MULTI_REPLY)], {"current_step": "requirement_collection"}),
    # 同一单只有 3 天：开头由代码写天数提醒，介绍照样要在
    "destination_multi_city_short": lambda: turn("t33", "北京出发去上海、天津，3天2人", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 3, "budget_min": 3000,
                                       "budget_max": 8000, "travel_styles": ["food", "culture"], "destination": "上海、天津",
                                       "adult_count": 2}),
        AIMessage(content=MULTI_REPLY)], {"current_step": "requirement_collection"}),
    # 前端带了结构化表单：模型把天数读成 6、没传目的地，以表单为准（4 天、上海、天津、5 人）
    "form_overrides_model": lambda: turn("t35", "我想去上海、天津旅行……（表单文字）", [
        tc("record_requirement_tool", {"departure_city": "北京", "departure_date": D(1), "travel_days": 6, "budget_min": 3000,
                                       "budget_max": 8000, "travel_styles": ["food", "culture"], "adult_count": 2}),
        AIMessage(content=MULTI_REPLY)], {"current_step": "requirement_collection"},
        form={"departure_city": "北京", "departure_date": D(1), "travel_days": 4, "destination": "上海、天津",
              "adult_count": 5, "budget_min": 3000, "budget_max": 8000, "transport_types": ["train"],
              "travel_styles": ["food", "culture"], "food_preferences": ["specialty", "chain", "local"]}),
    # 天数不够，用户坚持不改：确认目的地这一步就拦下（以前要到第 6 步交行程才拦）
    "select_destination_short": lambda: turn("t34", "就按 3 天，不改了", [
        tc("select_destination_tool", {"destination": "上海、天津"}), AIMessage(content="好的。")],
        {"current_step": "destination_recommendation", "user_requirement": REQ(destination="上海、天津", travel_days=3)}),

    # ===== 改需求：都在模型跑之前由代码写状态 =====
    # 改天数：已经订过车票酒店的步骤，天数一变就得回交通步重查，旧车次/酒店不能留
    "days_change_booked": lambda: turn("t50", "改成5天吧", [AIMessage(content="好的，天数已改为 5 天。")],
        {"current_step": "budget_summarization", "selected_destination": "上海",
         "user_requirement": REQ(travel_days=3), "itinerary": [{"day_number": 1}]}),
    # 改天数但排不下：不改，如实告诉用户（两座城 4 天变 1 天）
    "days_change_refused": lambda: turn("t51", "改成1天", [AIMessage(content="好的。")],
        {"current_step": "budget_summarization", "selected_destination": "上海、苏州",
         "user_requirement": REQ(destination="上海、苏州", travel_days=4)}),
    # 换交通方式：回到交通步，交通方式换成飞机
    "transport_switch_flight": lambda: turn("t52", "换成飞机吧", [AIMessage(content="好的，改查航班。")],
        {"current_step": "accommodation_planning", "selected_destination": "上海",
         "user_requirement": REQ(transport_types=["train"]), "selected_transport": "train"}),
    # 换目的地：过了目的地步说"换成苏州"，回目的地步，需求里的目的地改掉
    "destination_switch_suzhou": lambda: turn("t53", "换成苏州", [AIMessage(content="好的，改为苏州。")],
        {"current_step": "budget_summarization", "selected_destination": "上海",
         "user_requirement": REQ(destination="上海"), "itinerary": [{"day_number": 1}]}),
    # 否定句：说了不去上海，不能把上海当成要去的城市写进需求
    "negation_keeps_destination": lambda: turn("t54", "上海就不去了", [AIMessage(content="好的，那您想去哪里？")],
        {"current_step": "destination_recommendation", "user_requirement": REQ(destination="上海")}),
    # 否定 + 替换：被否定的那座城不能留在新目的地里
    "negation_then_replace": lambda: turn("t55", "不去上海了，改成苏州", [AIMessage(content="好的，改去苏州。")],
        {"current_step": "accommodation_planning", "selected_destination": "上海",
         "user_requirement": REQ(destination="上海")}),
    # 改天数但还没订车票酒店：只改天数，不用回退
    "days_change_before_booking": lambda: turn("t56", "多玩两天", [AIMessage(content="好的，改成 5 天。")],
        {"current_step": "destination_recommendation", "selected_destination": "上海",
         "user_requirement": REQ(travel_days=3)}),
    # 换交通只说方式词（"飞机吧"）：也算换，回到交通步
    "transport_switch_bare": lambda: turn("t57", "飞机吧", [AIMessage(content="好的，改查航班。")],
        {"current_step": "accommodation_planning", "selected_destination": "上海",
         "user_requirement": REQ(transport_types=["train"]), "selected_transport": "train"}),
    # 加城市（没经过"加还是换"的追问）：直接加进路线，回目的地步
    "destination_add_direct": lambda: turn("t58", "也想去苏州", [AIMessage(content="好的，加上苏州。")],
        {"current_step": "accommodation_planning", "selected_destination": "上海",
         "user_requirement": REQ(destination="上海")}),
    # 住宿重选：说"酒店便宜点"，回到住宿步并按新条件筛
    "accommodation_cheaper": lambda: turn("t59", "酒店换成便宜点的", [AIMessage(content="好的，重新筛选住宿。")],
        {"current_step": "accommodation_planning", "selected_destination": "上海", "selected_transport": "train",
         "user_requirement": REQ(), "selected_hotels": ["上海（x）：全季，450元/晚"]}),
}

# 结果检查：✓ 本来只说明"没抛异常"，内容对不对得自己翻 offline_result.json。
# 这里给清理规则相关的场景写上检查，不满足就打 ✗。哪天删清理规则，先看这几条还过不过
def _day3(r) -> str:
    """推给前端的正文里"#### Day 3"那一段（到预算表为止）"""
    text = r["pushed_text"]
    return text[text.find("#### Day 3"):text.find("### 预算明细")] if "#### Day 3" in text else ""


def _between(text: str, a: str, b: str, x: str) -> bool:
    """x 出现在 a 和 b 之间"""
    return a in text and b in text and x in text and text.index(a) < text.index(x) < text.index(b)


CHECKS = {
    "destination_multi_city": [
        ("两座城的介绍都在", lambda r: "外滩" in r["pushed_text"] and "五大道" in r["pushed_text"]),
        ("4 天够了，没有天数提醒", lambda r: "至少需要" not in r["pushed_text"]),
        ("模型编的气温删掉了", lambda r: "12~19" not in r["pushed_text"]),
        ("上海的天气在上海那一段里", lambda r: _between(r["pushed_text"], "### 上海", "### 天津", "°C")),
        ("城市标题不重复", lambda r: r["pushed_text"].count("### 上海") == 1 and r["pushed_text"].count("### 天津") == 1),
        ("问句在最后", lambda r: r["pushed_text"].rstrip().endswith("的顺序游玩？")),
    ],
    "form_overrides_model": [
        ("天数、目的地、人数以表单为准", lambda r: r["req"] == {"travel_days": 4, "destination": "上海、天津", "adult_count": 5}),
    ],
    "destination_multi_city_short": [
        ("开头是代码写的天数提醒", lambda r: r["pushed_text"].lstrip().startswith("⚠️") and "至少需要 4 天" in r["pushed_text"]),
        ("天数不够介绍也在", lambda r: "外滩" in r["pushed_text"] and "五大道" in r["pushed_text"]),
    ],
    "select_destination_short": [
        ("天数不够不让确认目的地", lambda r: r["state_step"] == "destination_recommendation"),
        ("工具把原因告诉了模型", lambda r: any("至少需要 4 天" in m for m in r["tool_msgs"])),
    ],
    # 假 12306 有 07:00 / 09:00 / 14:00 三趟：去程该挑上午的 G1，返程该挑下午的 G5（以前两段都挑同一种）
    "train_auto": [
        ("去程上午、返程下午", lambda r: len(r["legs"] or []) == 2 and "G1" in r["legs"][0] and "G5" in r["legs"][-1]),
    ],
    "flight_auto": [
        ("票价来自票价接口", lambda r: all("元" in leg for leg in (r["legs"] or [])) and bool(r["legs"])),
    ],
    "destination_add_ask": [
        ("代码问加还是换", lambda r: "加进这次行程" in r["pushed_text"] and "换成只去石家庄" in r["pushed_text"]),
        ("模型没跑、行程没动", lambda r: not r.get("llm_tools") and r["state_step"] == "budget_summarization"
                                     and (r.get("req") or {}).get("destination") == "上海、天津"),
    ],
    "destination_add_answer": [
        ("石家庄加进去了", lambda r: (r.get("req") or {}).get("destination") == "上海、天津、石家庄"),
        ("回到目的地步", lambda r: r["state_step"] == "destination_recommendation"),
        ("代码写了天数提醒", lambda r: "至少需要 6 天" in r["pushed_text"]),
    ],
    "go_back_destination_named": [
        ("旧目的地的天气没再补", lambda r: "### 上海" not in r["pushed_text"] and "### 天津" not in r["pushed_text"]),
        ("最前面说明旧的预订作废了", lambda r: r["pushed_text"].startswith("好的，目的地改为福州、厦门") and "作废" in r["pushed_text"]),
        ("需求里的目的地换成了新的", lambda r: (r.get("req") or {}).get("destination") == "福州、厦门"),
    ],
    "destination_wish_change": [
        ("旧目的地没再出现", lambda r: "福州" not in r["pushed_text"] and "厦门" not in r["pushed_text"]),
        ("按进入目的地步补了新城市的天气", lambda r: "数据来源：高德天气" in r["pushed_text"]),
        ("需求里的目的地换成了石家庄", lambda r: (r.get("req") or {}).get("destination") == "石家庄"),
    ],
    # ===== 改需求：代码先写状态 =====
    "days_change_booked": [
        ("天数改成 5 天", lambda r: (r.get("req") or {}).get("travel_days") == 5),
        ("回到交通步重查", lambda r: r["state_step"] == "transport_planning"),
        ("说明了旧车次酒店作废", lambda r: "已从 3 天改为 5 天" in r["pushed_text"] and "作废" in r["pushed_text"]),
    ],
    "days_change_refused": [
        ("天数没被改", lambda r: (r.get("req") or {}).get("travel_days") == 4),
        ("拒绝并说明了原因", lambda r: "天数没有改" in r["pushed_text"]),
    ],
    "transport_switch_flight": [
        ("回到交通步", lambda r: r["state_step"] == "transport_planning"),
        ("交通方式换成飞机", lambda r: r.get("transport") == ["flight"]),
        ("说明里写了重新查询", lambda r: "重新查询" in r["pushed_text"]),
    ],
    "destination_switch_suzhou": [
        ("回到目的地步", lambda r: r["state_step"] == "destination_recommendation"),
        ("需求里的目的地换成苏州", lambda r: (r.get("req") or {}).get("destination") == "苏州"),
        ("说明了旧的预订作废", lambda r: "目的地改为苏州" in r["pushed_text"]),
    ],
    "negation_keeps_destination": [
        ("需求里的目的地没被改动", lambda r: (r.get("req") or {}).get("destination") == "上海"),
        ("仍停在目的地步", lambda r: r["state_step"] == "destination_recommendation"),
        ("没把否定句当成新目的地", lambda r: "、" not in r["pushed_text"] or "苏州" not in r["pushed_text"]),
    ],
    "negation_then_replace": [
        ("被否定的上海没留下", lambda r: (r.get("req") or {}).get("destination") == "苏州"),
        ("回到目的地步", lambda r: r["state_step"] == "destination_recommendation"),
    ],
    "days_change_before_booking": [
        ("天数从 3 天加到 5 天", lambda r: (r.get("req") or {}).get("travel_days") == 5),
        ("还没订交通，不用回退", lambda r: r["state_step"] == "destination_recommendation"),
        ("说明里写了新天数", lambda r: "5 天" in r["pushed_text"]),
    ],
    "transport_switch_bare": [
        ("只说方式词也算换", lambda r: r["state_step"] == "transport_planning" and r.get("transport") == ["flight"]),
    ],
    "destination_add_direct": [
        ("苏州加进路线，上海还在", lambda r: (r.get("req") or {}).get("destination") == "上海、苏州"),
        ("回到目的地步", lambda r: r["state_step"] == "destination_recommendation"),
    ],
    "accommodation_cheaper": [
        ("回到住宿步", lambda r: r["state_step"] == "accommodation_planning"),
        ("写入了便宜一档的搜索条件", lambda r: bool(r.get("accom_prefs"))),
        ("旧的酒店列表没留着", lambda r: not r.get("hotels")),
    ],
    "itinerary": [
        ("条目太短第一次退回重写", lambda r: "写得太短的条目" in str(r.get("tool_msgs"))),
        ("第二次照收，行程出来了", lambda r: r["itinerary_ready"] and "#### Day 3" in r["pushed_text"]),
        ("没拿套话把短条目补长", lambda r: "按现场情况调整" not in r["pushed_text"]),
    ],
    "itinerary_return_morning": [
        ("行程正文出来了", lambda r: r["itinerary_ready"] and "#### Day 3" in r["pushed_text"]),
        ("返程之后不补中午下午晚上", lambda r: all(f"**{x}**" not in _day3(r) for x in ("中午", "下午", "晚上"))),
        ("末日只有一条返程", lambda r: _day3(r).count("G2") == 1),
    ],
    "itinerary_return_evening_unmarked": [
        ("行程正文出来了", lambda r: r["itinerary_ready"] and "#### Day 3" in r["pushed_text"]),
        ("“回北京”认成了返程，没再补一条", lambda r: _day3(r).count("G2") == 1 and "按已确认班次返程" not in _day3(r)),
        ("晚上的车，中午下午照常补上", lambda r: "**中午**" in _day3(r) and "**下午**" in _day3(r)),
        ("第一次缺时段先退回模型补", lambda r: "行程还要改一下再交" in str(r.get("tool_msgs"))),
        ("第 1 天在车上的那两条删掉了", lambda r: "沈大成" not in r["pushed_text"].split("#### Day 2")[0]),
    ],
    "leak_scrub": [
        ("协议标记清掉了", lambda r: "✿" not in r["pushed_text"]),
        ("工具名、参数清掉了", lambda r: "query_destination_info" not in r["pushed_text"]
                                       and "destination" not in r["pushed_text"]),
        ("标记前面那句还在", lambda r: "好的，我来帮您规划。" in r["pushed_text"]),
        ("RETURN 后面的回答还在", lambda r: "请问您打算从哪里出发、玩几天？" in r["pushed_text"]),
    ],
    "destination": [
        ("模型编的气温删掉了", lambda r: "8~18" not in r["pushed_text"]),
        ("代码查的天气补上了", lambda r: "数据来源：高德天气" in r["pushed_text"]),
        ("推荐内容还在", lambda r: "拙政园" in r["pushed_text"]),
    ],
    "destination_followup": [
        ("回复不是空的", lambda r: bool(r["pushed_text"].strip())),
        ("模型编的气温删掉了", lambda r: "15℃" not in r["pushed_text"]),
        ("补上了代码查的天气", lambda r: "数据来源：高德天气" in r["pushed_text"]),
    ],
    "destination_followup_other": [
        ("模型的回答原样保留", lambda r: "更适合带老人" in r["pushed_text"]),
        ("没问天气就不追加天气块", lambda r: "高德天气" not in r["pushed_text"]),
    ],
    "destination_first_turn": [
        ("模型编的气温删掉了", lambda r: "8~18" not in r["pushed_text"]),
        ("代码查的天气补上了", lambda r: "数据来源：高德天气" in r["pushed_text"]),
        ("结尾的确认问句还在最后", lambda r: r["pushed_text"].rstrip().endswith("请问是否确认选择上海？")),
    ],
}


def _check(name, res) -> list[str]:
    """返回没通过的检查项；场景本身抛了异常就不再查内容"""
    if not isinstance(res, dict) or res.get("error"):
        return []
    return [label for label, ok in CHECKS.get(name, []) if not ok(res)]

async def _two_turns(conv, first, second, values):
    a = await turn(conv, first, [AIMessage(content="好的")], values)
    b = await turn(conv, second, [AIMessage(content="好的，继续为您安排。")])
    return {**b, "first_state": a["state_step"], "first_text": a["text"]}


async def submit_train():
    """train_manual 之后用户在卡片里选第一趟提交"""
    from app.capabilities.train_multi_segment.train_flow import apply_train_selection
    from app.capabilities.train_multi_segment.train_agent_tool import get_cached_payload
    from app.capabilities.train_multi_segment.train_skill_schema import TrainSubmitPayload
    cached = get_cached_payload("t1")
    segs = [{"segment_id": s.segment_id, "option_id": s.train_list[0].option_id} for s in cached.segments]
    r = await apply_train_selection("t1", TrainSubmitPayload.model_validate({"segments": segs}))
    again = await apply_train_selection("t1", TrainSubmitPayload.model_validate({"segments": segs}))
    return {"first": r.model_dump(), "again": again.model_dump()}

async def submit_driving():
    from app.capabilities.driving_multi_segment.driving_flow import apply_driving_selection
    from app.capabilities.driving_multi_segment.driving_agent_tool import get_cached_payload
    from app.capabilities.driving_multi_segment.driving_skill_schema import DrivingSubmitPayload
    cached = get_cached_payload("t6")
    segs = [{"segment_id": s.segment_id} for s in cached.segments]
    r = await apply_driving_selection("t6", DrivingSubmitPayload.model_validate({"segments": segs}))
    return r.model_dump()

async def main():
    patch()
    import app.tools.mcp_tools as mt
    _orig_weather = mt.get_weather_tools
    async def _weather_tools():
        if FAIL.get("weather_tools_raise"):
            raise RuntimeError("所有 MCP 服务均不可用")
        return await _orig_weather()
    mt.get_weather_tools = _weather_tools
    want = sys.argv[1:] or list(SCENARIOS) + ["submit_train", "submit_driving", "registry", "graph_nodes"]
    out = {}
    for name in want:
        FAIL.clear()
        if name == "submit_train":
            out[name] = await submit_train()
        elif name == "submit_driving":
            out[name] = await submit_driving()
        elif name == "registry":
            from app.agents.handoffs.travel_agent import create_travel_agent
            node = (await create_travel_agent()).nodes["tools"].bound
            out[name] = sorted(getattr(node, "tools_by_name", None) or getattr(node, "_tools_by_name", {}))
        elif name == "graph_nodes":
            from app.agents.handoffs.travel_agent import create_travel_agent
            out[name] = sorted((await create_travel_agent()).get_graph().nodes)
        else:
            out[name] = await SCENARIOS[name]()
    dest = os.environ.get("OUT") or str(Path(__file__).with_name("offline_result.json"))
    open(dest, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    for name, res in out.items():
        err = res.get("error") if isinstance(res, dict) else None
        failed = _check(name, res)
        if failed:
            err = "内容检查没过：" + "、".join(failed)
        if err:
            print(f"✗ {name}：{err}", file=sys.stderr)
        else:
            note = f"（内容检查 {len(CHECKS[name])} 项通过）" if name in CHECKS else ""
            print(f"✓ {name}{note}", file=sys.stderr)
    print(f"结果已写入 {dest}", file=sys.stderr)
    # 这次跑下来各个指标涨了多少（线上就是 /metrics 里这些数），对照日志看清理、补位、天气块有没有按预期发生
    from prometheus_client import REGISTRY
    lines = [f"  {m.name}{{{','.join(f'{k}={v}' for k, v in smp.labels.items())}}} = {smp.value:g}"
             for m in REGISTRY.collect() if m.name.startswith("routemind_")
             for smp in m.samples if smp.name.endswith("_total") and smp.value]
    print("本次指标：\n" + ("\n".join(lines) or "  （无）"), file=sys.stderr)
asyncio.run(main())
