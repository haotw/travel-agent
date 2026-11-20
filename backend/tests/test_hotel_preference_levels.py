"""IP-006：前端住宿档位在手动/自动查询中必须保持独立语义。"""
from types import SimpleNamespace

import pytest

from app.capabilities.hotel_multi_segment.hotel_flow import _accom_types, _segments
from app.capabilities.hotel_multi_segment.hotel_parser import build_args
from app.tools.state_transition import _apply_trip_form


def state_for(accommodation_types: list[str]) -> dict:
    return {
        "selected_destination": "上海",
        "user_requirement": {
            "departure_city": "北京",
            "destination": "上海",
            "departure_date": "2026-11-28",
            "travel_days": 3,
            "adult_count": 2,
            "children_count": 0,
            "accommodation_types": accommodation_types,
        },
    }


@pytest.mark.parametrize(("types", "label", "stars"), [
    ([], "不限", [0.0, 5.0]),
    (["economy_hotel"], "经济型", [0.0, 3.0]),
    (["comfort_hotel"], "舒适型", [3.0, 4.0]),
    (["star_hotel"], "高端豪华", [4.0, 5.0]),
    (["hostel"], "民宿", [0.0, 5.0]),
])
def test_form_levels_produce_expected_labels_and_star_ranges(types, label, stars):
    segment = _segments(state_for(types))[0]
    assert segment.priceLevel == label
    args = build_args(
        SimpleNamespace(name="searchHotels"), "上海", "2026-11-28", 2, 2,
        segment.priceLevel, 10,
    )
    assert args["filterOptions"]["starRatings"] == stars


def test_empty_form_selection_is_confirmed_as_unrestricted_not_economy():
    state = state_for([])
    assert _accom_types(state) == ["any_hotel"]
    assert _segments(state)[0].criteriaLabel == "不限"


def test_manual_form_empty_selection_overrides_model_guess():
    merged, changed = _apply_trip_form(
        {"accommodation_types": []}, {"accommodation_types": ["star_hotel"]},
    )
    assert merged["accommodation_types"] == []
    assert changed["accommodation_types"] == (["star_hotel"], [])
