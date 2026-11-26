"""L1/L2：天气带状态、lookup 通道、交通方式短句/反问

都不联网：
- 天气只测"从状态补城市/日期"的纯函数和分流判定；
- lookup 的渲染用假搜索工具验证（真查询在离线回归里另有假 MCP 覆盖）；
- 交通短句/反问是纯字符串规则。
"""
import asyncio
import json

from app.services.turn_plan import plan_turn
from app.services.transport_switch_service import bare_mode_switch, switch_suggestion
from app.services.weather_reply import _state_cities, _trip_window


async def _forbidden(*args, **kwargs):
    raise AssertionError("这条消息不该调用模型路由")


def _plan(content, **kwargs):
    return asyncio.run(plan_turn(content, **kwargs))


# ===== 天气：从会话状态补城市/日期 =====
def test_state_cities_from_selected_destination():
    assert _state_cities({"selected_destination": "天津、上海"}) == ["天津", "上海"]


def test_state_cities_from_requirement():
    assert _state_cities({"user_requirement": {"destination": "杭州"}}) == ["杭州"]
    assert _state_cities({}) == []
    assert _state_cities(None) == []


def test_trip_window():
    state = {"user_requirement": {"departure_date": "2026-12-01", "travel_days": 4}}
    assert _trip_window(state) == ("2026-12-01", 4)
    assert _trip_window({"user_requirement": {"travel_days": 4}}) == ("", 0)
    assert _trip_window({"user_requirement": {"departure_date": "2026-12-01", "travel_days": 0}}) == ("", 0)


def test_midflow_weather_without_city_uses_state():
    # "那几天天气怎么样"没点名城市，但会话里有目的地：仍走天气通道，不能交给模型
    p = _plan("那几天天气怎么样", state={"selected_destination": "杭州"}, router=_forbidden)
    assert p.channel == "weather"


# ===== lookup：酒店/美食/景点走代码查询 =====
def test_hotel_lookup_channel():
    p = _plan("杭州有哪些酒店推荐", router=_forbidden)
    assert p.channel == "lookup"


def test_food_lookup_channel():
    p = _plan("杭州有什么好吃的", router=_forbidden)
    assert p.channel == "lookup"


def test_attraction_lookup_channel():
    p = _plan("杭州有什么值得去的景点", router=_forbidden)
    assert p.channel == "lookup"


def test_hotel_price_change_is_not_lookup():
    # "酒店太贵了"是在改条件，不是打听信息 → 交给状态机/预处理器
    from app.agents.routers.chat_router import RouterResult

    async def _agent_router(*args, **kwargs):
        return RouterResult(is_itinerary_planning=True, inference_log="stub", skills=[])

    p = _plan("酒店太贵了", router=_agent_router)
    assert p.channel == "agent"


def test_planning_with_hotel_word_is_not_lookup():
    from app.agents.routers.chat_router import RouterResult

    async def _agent_router(*args, **kwargs):
        return RouterResult(is_itinerary_planning=True, inference_log="stub", skills=[])

    p = _plan("帮我规划杭州3日游，推荐个酒店", router=_agent_router)
    assert p.channel == "agent"


# ===== 交通方式：光说方式 / 引导式反问 =====
def test_bare_mode_switch():
    assert bare_mode_switch("飞机吧", "train") == "flight"
    assert bare_mode_switch("那就高铁", "flight") == "train"
    assert bare_mode_switch("坐飞机吧", "train") == "flight"
    assert bare_mode_switch("飞机", "train") == "flight"


def test_bare_mode_switch_rejects_questions_and_noise():
    assert bare_mode_switch("飞机呢", "train") is None       # 问句，不直接换
    assert bare_mode_switch("飞机快吗", "train") is None
    assert bare_mode_switch("飞机场怎么去", "train") is None  # 问路
    assert bare_mode_switch("高铁吧", "train") is None        # 和现在一样


def test_switch_suggestion():
    # 像在犹豫/提问：反问一句，让用户明确说
    text = switch_suggestion("飞机呢", "train")
    assert text and "换成飞机" in text
    # 已经能确定是换：不用反问
    assert switch_suggestion("飞机吧", "train") is None
    # 问路/问时刻：不反问
    assert switch_suggestion("飞机场怎么去", "train") is None
    assert switch_suggestion("航班几点", "train") is None


# ===== lookup 渲染：用假搜索工具，验证"带来源、不编" =====
class _FakeSearchTool:
    name = "search_travel_info"

    async def ainvoke(self, args):
        return json.dumps({
            "query": args["query"],
            "answer": "杭州小吃集中在河坊街一带。",
            "results": [
                {"title": "知味观", "url": "https://example.com/a", "content": "..."},
                {"title": "河坊街", "url": "https://example.com/b", "content": "..."},
            ],
        }, ensure_ascii=False)


class _BoomSearchTool(_FakeSearchTool):
    async def ainvoke(self, args):
        raise RuntimeError("搜索服务挂了")


def _patch_search(monkeypatch, tool):
    import app.tools.mcp_tools as mt

    async def _tools():
        return [tool]

    monkeypatch.setattr(mt, "get_search_tools", _tools)


def test_lookup_renders_answer_and_sources(monkeypatch):
    from app.services.lookup_query import try_lookup_query

    _patch_search(monkeypatch, _FakeSearchTool())
    text = asyncio.run(try_lookup_query("杭州有什么好吃的", state=None))
    assert "河坊街" in text  # 摘要
    assert "https://example.com/a" in text  # 来源链接
    assert "Tavily" in text  # 来源说明


def test_lookup_failure_does_not_fabricate(monkeypatch):
    from app.services.lookup_query import try_lookup_query

    _patch_search(monkeypatch, _BoomSearchTool())
    text = asyncio.run(try_lookup_query("杭州有什么好吃的", state=None))
    assert "没查到" in text
    assert "知味观" not in text  # 失败时不能编出具体店名


def test_lookup_uses_state_city(monkeypatch):
    from app.services.lookup_query import try_lookup_query

    _patch_search(monkeypatch, _FakeSearchTool())
    text = asyncio.run(try_lookup_query("有什么好吃的", state={"selected_destination": "杭州"}))
    assert "杭州" in text
