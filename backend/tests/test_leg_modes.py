"""分段混合交通的规则测试

测四件事：
1. 默认方式从 transport_types 取；
2. leg_modes 里写了的段覆盖默认；
3. legs_for_mode 只返回属于某种方式的段；
4. 三种 flow 的 *_mode_requested 在混合时都能识别到自己的段。
"""
from app.capabilities.base.transport import (
    default_transport_mode,
    legs_for_mode,
    transport_mode_of,
)
from app.capabilities.driving_multi_segment.driving_flow import driving_mode_requested
from app.capabilities.flight_multi_segment.flight_flow import flight_mode_requested
from app.capabilities.train_multi_segment.train_flow import train_mode_requested


def base_state(**overrides) -> dict:
    """北京→上海→苏州→北京，默认高铁"""
    state = {
        "selected_destination": "上海、苏州",
        "user_requirement": {
            "departure_city": "北京",
            "destination": "上海、苏州",
            "departure_date": "2026-12-01",
            "travel_days": 4,
            "city_stays": [],
            "transport_types": ["train"],
        },
    }
    state.update(overrides)
    return state


def test_default_mode_from_transport_types():
    assert default_transport_mode(base_state()) == "train"
    flight_state = base_state()
    flight_state["user_requirement"] = {**flight_state["user_requirement"], "transport_types": ["flight"]}
    assert default_transport_mode(flight_state) == "flight"


def test_leg_mode_overrides_default():
    state = base_state(leg_modes={"上海→苏州": "flight"})
    assert transport_mode_of(state, "北京→上海") == "train"
    assert transport_mode_of(state, "上海→苏州") == "flight"
    assert transport_mode_of(state, "苏州→北京") == "train"


def test_legs_for_mode_splits_segments():
    state = base_state(leg_modes={"上海→苏州": "flight"})
    train_legs = [f"{frm}→{to}" for frm, to, _ in legs_for_mode(state, "train")]
    flight_legs = [f"{frm}→{to}" for frm, to, _ in legs_for_mode(state, "flight")]

    assert train_legs == ["北京→上海", "苏州→北京"]
    assert flight_legs == ["上海→苏州"]


def test_mode_requested_follows_leg_modes():
    state = base_state(leg_modes={"上海→苏州": "flight"})
    assert train_mode_requested(state) is True
    assert flight_mode_requested(state) is True
    assert driving_mode_requested(state) is False


def test_no_leg_modes_keeps_old_behavior():
    """leg_modes 为空时，和原来的单方式行为完全一致"""
    state = base_state()
    train_legs = [f"{frm}→{to}" for frm, to, _ in legs_for_mode(state, "train")]
    assert train_legs == ["北京→上海", "上海→苏州", "苏州→北京"]
    assert legs_for_mode(state, "flight") == []
    assert train_mode_requested(state) is True
    assert flight_mode_requested(state) is False
