"""IP-008：住宿分档排序、未知星级、低价分页兜底和价格条件覆盖。"""
import json

import pytest

from app.capabilities.hotel_multi_segment.hotel_agent_tool import (
    _filter_and_sort,
    _query_one_segment,
)
from app.capabilities.hotel_multi_segment.hotel_flow import _hotel_signature, _segments
from app.capabilities.hotel_multi_segment.hotel_skill_schema import HotelOption, HotelSegmentInput
from app.services.replan_service import _accommodation_update, _price_bounds, parse_accommodation_intent


def option(name: str, price: float, star: float) -> HotelOption:
    return HotelOption(
        hotel_id=name, hotelName=name, totalPrice=price * 2,
        pricePerNight=price, starRating=star, address=f"{name}地址",
    )


def raw_hotels(rows: list[tuple[str, float, float]], token: str = "") -> list[dict]:
    body = {
        "success": True,
        "code": 2000,
        "hotelInformationList": [
            {
                "name": name, "address": f"{name}地址", "starRating": star,
                "price": {"hasPrice": True, "lowestPrice": price},
            }
            for name, price, star in rows
        ],
    }
    if token:
        body["nextPageToken"] = token
    return [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}]


def segment(level: str, **updates) -> HotelSegmentInput:
    base = HotelSegmentInput(
        city="上海", checkInDate="2026-11-22", checkOutDate="2026-11-24",
        guestCount=2, priceLevel=level,
    )
    return base.model_copy(update=updates)


def test_tier_weights_change_the_default_order_inside_each_segment():
    choices = [option("低价三星", 100, 3), option("高价四星", 200, 4)]
    assert _filter_and_sort(choices, segment("经济型"))[0].hotelName == "低价三星"
    assert _filter_and_sort(choices, segment("舒适型"))[0].hotelName == "低价三星"
    assert _filter_and_sort(choices, segment("高端豪华"))[0].hotelName == "高价四星"


def test_normalization_is_independent_for_each_city_and_date_segment():
    shanghai = [option("上海低价", 100, 3), option("上海高星", 200, 4)]
    tianjin = [option("天津低价", 300, 3), option("天津高星", 600, 4)]
    shanghai_names = [item.hotelName.replace("上海", "") for item in _filter_and_sort(shanghai, segment("经济型"))]
    tianjin_segment = segment("经济型").model_copy(update={"city": "天津", "checkInDate": "2026-11-24"})
    tianjin_names = [item.hotelName.replace("天津", "") for item in _filter_and_sort(tianjin, tianjin_segment)]
    assert shanghai_names == tianjin_names == ["低价", "高星"]


def test_zero_star_is_unknown_and_not_used_as_a_real_low_star_value():
    choices = [option("未知星级", 80, 0), option("明确三星", 100, 3)]
    assert _filter_and_sort(choices, segment("经济型"))[0].hotelName == "明确三星"
    # 用户明确说“便宜点”时，价格排序仍优先于默认档位算法。
    assert _filter_and_sort(choices, segment("经济型", sortPreference="cheaper"))[0].hotelName == "未知星级"


@pytest.mark.asyncio
async def test_empty_price_query_widens_paginates_then_filters_locally():
    class FakeTool:
        name = "searchHotels"

        def __init__(self):
            self.calls = []

        async def ainvoke(self, args):
            self.calls.append(args)
            if len(self.calls) == 1:  # MCP 带 maxPricePerNight 时错误返回空
                return raw_hotels([])
            if len(self.calls) == 2:  # 宽查第一页只有超预算门店，但有下一页
                return raw_hotels([("原酒店", 535, 3), ("昂贵酒店", 900, 4)], "page-2")
            return raw_hotels([("便宜酒店A", 351, 3), ("便宜酒店B", 526, 4)])

    tool = FakeTool()
    result = await _query_one_segment(
        tool, "h1", segment("舒适型", priceMax=534.99, sortPreference="cheaper"), 10,
    )
    assert [item.hotelName for item in result.hotel_list] == ["便宜酒店A", "便宜酒店B"]
    assert len(tool.calls) == 3
    assert tool.calls[0]["hotelTags"]["maxPricePerNight"] == 534.99
    assert "maxPricePerNight" not in tool.calls[1].get("hotelTags", {})
    assert tool.calls[2]["nextPageToken"] == "page-2"


@pytest.mark.parametrize("text", ["舒适型｜≤800元/晚", "舒适型 <800", "酒店不高于800元"])
def test_symbol_and_bare_max_price_are_parsed(text: str):
    assert _price_bounds(text) == (None, 800.0)


def test_new_explicit_global_price_replaces_stale_city_price_and_changes_signature():
    state = {
        "current_step": "accommodation_planning",
        "selected_destination": "上海、天津",
        "user_requirement": {
            "departure_city": "北京", "destination": "上海、天津",
            "departure_date": "2026-11-22", "travel_days": 4,
            "adult_count": 2, "accommodation_types": ["comfort_hotel"],
        },
        "accommodation_search_preferences": {
            "source": "explicit_user_replan",
            "default": {},
            "cities": {"上海": {"price_max": 534.99, "direction": "cheaper"}},
            "affected_cities": ["上海"],
        },
    }
    before = _segments(state)
    intent = parse_accommodation_intent(state, "舒适型｜≤800元/晚")
    req, prefs, _ = _accommodation_update(state, intent)
    changed = {**state, "user_requirement": req, "accommodation_search_preferences": prefs}
    after = _segments(changed)
    assert intent.price_max == 800
    assert all(item.priceMax == 800 for item in after)
    assert prefs["cities"]["上海"].get("price_max") is None
    assert _hotel_signature(before) != _hotel_signature(after)
