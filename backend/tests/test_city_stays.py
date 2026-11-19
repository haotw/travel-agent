import pytest
from pydantic import ValidationError

from app.core.trip_schedule import _leg_query_date, city_stay_days, stay_cost_per_room
from app.schemas.message import TripForm
from app.capabilities.hotel_multi_segment.hotel_flow import _stay_windows
from app.tools.itinerary_tools import _day_city_map


def _form(**overrides):
    data = {
        "departure_city": "北京",
        "departure_date": "2099-01-01",
        "travel_days": 5,
        "destination": "上海、杭州",
    }
    data.update(overrides)
    return TripForm(**data)


def test_city_stays_are_optional_and_keep_equal_fallback():
    form = _form()
    assert form.city_stays == []
    assert city_stay_days("北京", "上海、杭州", 5, form.city_stays) == [2, 3]


def test_custom_city_stays_override_equal_distribution():
    form = _form(city_stays=[{"city": "上海", "days": 3}, {"city": "杭州", "days": 2}])
    assert city_stay_days("北京", "上海、杭州", 5, form.city_stays) == [3, 2]


def test_departure_city_in_destinations_uses_route_order():
    form = _form(
        destination="上海、北京",
        city_stays=[{"city": "北京", "days": 2}, {"city": "上海", "days": 3}],
    )
    assert city_stay_days("北京", "上海、北京", 5, form.city_stays) == [2, 3]


@pytest.mark.parametrize(
    "city_stays",
    [
        [{"city": "杭州", "days": 2}, {"city": "上海", "days": 3}],
        [{"city": "上海", "days": 2}, {"city": "杭州", "days": 2}],
    ],
)
def test_trip_form_rejects_wrong_order_or_total(city_stays):
    with pytest.raises(ValidationError):
        _form(city_stays=city_stays)


def test_custom_city_stays_drive_transport_dates_and_hotel_budget():
    state = {
        "user_requirement": {
            "departure_city": "北京",
            "departure_date": "2099-01-01",
            "travel_days": 5,
            "destination": "上海、杭州",
            "city_stays": [{"city": "上海", "days": 3}, {"city": "杭州", "days": 2}],
        },
        "selected_destination": "上海、杭州",
    }
    legs = ["北京→上海", "上海→杭州", "杭州→北京"]
    assert [_leg_query_date(state, legs, i) for i in range(3)] == [
        "2099-01-01", "2099-01-04", "2099-01-05"
    ]
    assert stay_cost_per_room(
        "北京", "上海、杭州", 5, {"上海": 100, "杭州": 200},
        state["user_requirement"]["city_stays"],
    ) == 500
    assert _stay_windows(state) == [
        ("上海", "2099-01-01", "2099-01-04"),
        ("杭州", "2099-01-04", "2099-01-05"),
    ]
    assert _day_city_map(state) == ["上海", "上海", "上海", "杭州", "杭州"]

