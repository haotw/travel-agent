"""IP-006：路线内错日活动与真正路线外城市必须使用不同提示。"""
from langchain_core.messages import HumanMessage, ToolMessage

from app.tools.itinerary_tools import off_route_note


def route_state() -> dict:
    return {
        "selected_destination": "天津、上海",
        "user_requirement": {
            "departure_city": "北京",
            "destination": "天津、上海",
            "departure_date": "2026-11-28",
            "travel_days": 4,
            "city_stays": [],
        },
    }


def test_confirmed_city_written_on_wrong_day_is_not_reported_as_missing():
    messages = [
        HumanMessage(content="我想去天津、上海旅行"),
        ToolMessage(content="路线外城市：上海。", tool_call_id="route-1"),
    ]
    note = off_route_note(messages, route_state())
    assert "错误日期或时段" in note
    assert "上海仍保留在已确认路线中" in note
    assert "没有安排上海" not in note


def test_unconfirmed_city_still_gets_missing_route_guidance():
    messages = [
        HumanMessage(content="第 2 天去石家庄"),
        ToolMessage(content="路线外城市：石家庄。", tool_call_id="route-2"),
    ]
    note = off_route_note(messages, route_state())
    assert "没有安排石家庄" in note
    assert "把石家庄加进去" in note
