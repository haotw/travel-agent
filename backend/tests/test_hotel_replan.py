"""IP-003：住宿覆盖条件、查询参数、过滤、缓存与旧版本提交。"""
from types import SimpleNamespace

import pytest

from app.capabilities.hotel_multi_segment.hotel_agent_tool import (
    _PAYLOAD_CACHE,
    _filter_and_sort,
    validate_hotel_multi_submission,
)
from app.capabilities.hotel_multi_segment import hotel_flow as flow
from app.capabilities.hotel_multi_segment.hotel_flow import (
    _hotel_signature, _payload_for, _preserved_selection_ids, _segments,
)
from app.capabilities.hotel_multi_segment.hotel_parser import build_args
from app.capabilities.hotel_multi_segment.hotel_skill_schema import (
    HotelMultiSegmentItem,
    HotelMultiSegmentPayload,
    HotelMultiSegmentSubmitPayload,
    HotelOption,
    HotelSegmentInput,
    HotelSubmitSelection,
)


def option(name: str, price: float, star: float) -> HotelOption:
    return HotelOption(hotel_id=name, hotelName=name, totalPrice=price * 2,
                       pricePerNight=price, starRating=star, address="测试地址")


def test_flow_merges_global_and_city_specific_criteria():
    state = {
        "selected_destination": "合肥、上海",
        "user_requirement": {
            "departure_city": "天津", "destination": "合肥、上海",
            "departure_date": "2026-11-27", "travel_days": 5,
            "adult_count": 2, "children_count": 0,
            "accommodation_types": ["star_hotel"],
        },
        "accommodation_search_preferences": {
            "source": "explicit_user_replan",
            "default": {"direction": "better", "price_max": 800, "star_min": 4.5},
            "cities": {"合肥": {"type": "economy_hotel", "price_max": 300}},
        },
    }
    items = _segments(state)
    assert [item.city for item in items] == ["合肥", "上海"]
    assert items[0].priceLevel == "经济型" and items[0].priceMax == 300
    assert items[1].priceLevel == "星级酒店" and items[1].starMin == 4.5
    assert "≤300 元/晚" in items[0].criteriaLabel


def test_hotel_signature_changes_for_every_effective_filter():
    base = HotelSegmentInput(city="上海", checkInDate="2026-11-27", checkOutDate="2026-11-29")
    priced = base.model_copy(update={"priceMax": 500})
    tagged = base.model_copy(update={"requiredTags": ["免费取消"]})
    assert len({_hotel_signature([base]), _hotel_signature([priced]), _hotel_signature([tagged])}) == 3


def test_searchhotels_receives_native_price_star_and_tag_filters():
    tool = SimpleNamespace(name="searchHotels")
    args = build_args(tool, "上海", "2026-11-27", 2, 2, "星级酒店", 10,
                      price_max=800, star_min=4.0, required_tags=["免费取消"],
                      criteria_label="四星及以上｜≤800 元/晚")
    assert args["filterOptions"]["starRatings"] == [4.0, 5.0]
    assert args["hotelTags"] == {"maxPricePerNight": 800.0, "requiredTags": ["免费取消"]}
    assert "≤800 元/晚" in args["originQuery"]


def test_hard_filters_and_relative_sort_are_deterministic():
    options = [option("低价低分", 200, 3.0), option("当前酒店", 300, 4.8), option("高分", 450, 4.9)]
    segment = HotelSegmentInput(
        city="上海", checkInDate="2026-11-27", checkOutDate="2026-11-29",
        priceMax=500, starMin=4.5, excludedHotels=["当前酒店"], sortPreference="better",
    )
    assert [item.hotelName for item in _filter_and_sort(options, segment)] == ["高分"]


def test_old_hotel_card_version_is_rejected_before_option_lookup():
    key = "ip003-stale-hotel"
    hotel = option("候选酒店", 300, 4.5).model_copy(update={"hotel_id": "h1-1"})
    segment = HotelMultiSegmentItem(
        segment_id="h1", city="上海", checkInDate="2026-11-27", checkOutDate="2026-11-29",
        guestCount=2, priceLevel="经济型", mode="hotel", hotel_list=[hotel], candidate_version=2,
    )
    _PAYLOAD_CACHE.store(HotelMultiSegmentPayload(segments=[segment]), key)
    submitted = HotelMultiSegmentSubmitPayload(segments=[HotelSubmitSelection(
        segment_id="h1", mode="hotel", hotel_id="h1-1", candidate_version=1,
    )])
    result = validate_hotel_multi_submission(submitted, key)
    assert not result.ok and result.code == "STALE_CANDIDATE"


@pytest.mark.asyncio
async def test_city_requery_keeps_other_city_candidates_and_version(monkeypatch):
    key = "ip003-city-only"
    old_hefei = HotelMultiSegmentItem(
        segment_id="h1", city="合肥", checkInDate="2026-11-27", checkOutDate="2026-11-29",
        guestCount=2, priceLevel="星级酒店", mode="hotel", hotel_list=[option("合肥旧店", 500, 4.8)],
        candidate_version=3,
    )
    old_shanghai = HotelMultiSegmentItem(
        segment_id="h2", city="上海", checkInDate="2026-11-29", checkOutDate="2026-12-01",
        guestCount=2, priceLevel="星级酒店", mode="hotel", hotel_list=[option("上海原店", 800, 4.9)],
        candidate_version=7,
    )
    _PAYLOAD_CACHE.store(HotelMultiSegmentPayload(segments=[old_hefei, old_shanghai]), key)

    async def fake_build(segments, max_options_per_segment=10, cache_key=None):
        assert [item.city for item in segments] == ["合肥"]
        fresh = HotelMultiSegmentItem(
            segment_id="h1", city="合肥", checkInDate=segments[0].checkInDate,
            checkOutDate=segments[0].checkOutDate, guestCount=2, priceLevel="经济型",
            mode="hotel", hotel_list=[option("合肥新店", 280, 4.6)],
        )
        return HotelMultiSegmentPayload(segments=[fresh])

    monkeypatch.setattr(flow, "build_hotel_multi_segment_payload", fake_build)
    inputs = [
        HotelSegmentInput(city="合肥", checkInDate="2026-11-27", checkOutDate="2026-11-29",
                          priceLevel="经济型", priceMax=300),
        HotelSegmentInput(city="上海", checkInDate="2026-11-29", checkOutDate="2026-12-01",
                          priceLevel="星级酒店"),
    ]
    state = {"accommodation_search_preferences": {
        "source": "explicit_user_replan", "affected_cities": ["合肥"],
    }}
    payload = await _payload_for(key, inputs, state)
    assert payload.segments[0].city == "合肥" and payload.segments[0].candidate_version == 4
    assert payload.segments[0].hotel_list[0].hotel_id == "h1-1"
    assert payload.segments[1] is old_shanghai and payload.segments[1].candidate_version == 7


def test_unaffected_city_is_preselected_from_backup():
    shanghai = HotelMultiSegmentItem(
        segment_id="h2", city="上海", checkInDate="2026-11-29", checkOutDate="2026-12-01",
        guestCount=2, priceLevel="星级酒店", mode="hotel",
        hotel_list=[option("上海原店", 800, 4.9).model_copy(update={"hotel_id": "h2-1"})],
    )
    state = {
        "accommodation_search_preferences": {
            "source": "explicit_user_replan", "affected_cities": ["合肥"],
        },
        "replan_backup": {"selected_hotels": ["上海（2026-11-29 至 2026-12-01）：上海原店，800元/晚"]},
    }
    assert _preserved_selection_ids(state, HotelMultiSegmentPayload(segments=[shanghai])) == {"h2": "h2-1"}


def test_legacy_unsourced_time_range_override_is_ignored():
    state = {
        "selected_destination": "天津",
        "user_requirement": {
            "departure_city": "北京", "destination": "天津",
            "departure_date": "2026-11-28", "travel_days": 3,
            "adult_count": 2, "accommodation_types": ["star_hotel"],
        },
        "accommodation_search_preferences": {
            "default": {"price_min": 7, "price_max": 37},
            "cities": {"天津": {"price_min": 7, "price_max": 37}},
            "affected_cities": ["天津"],
        },
    }
    segment = _segments(state)[0]
    assert segment.priceMin is None and segment.priceMax is None
    assert "7" not in segment.criteriaLabel and "37" not in segment.criteriaLabel

