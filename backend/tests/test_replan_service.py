"""IP-003：跨步骤重选条件必须和回退一起落库。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.core.state import CLEAR
from app.services.replan_service import (
    _price_bounds,
    apply_replan_request,
    fresh_form_reset_update,
    parse_accommodation_intent,
    reset_for_form_submission,
)


def base_state(step: str = "budget_summarization") -> dict:
    return {
        "current_step": step,
        "selected_destination": "合肥、上海",
        "user_requirement": {
            "departure_city": "天津",
            "destination": "合肥、上海",
            "departure_date": "2026-11-27",
            "travel_days": 5,
            "transport_types": ["train"],
            "accommodation_types": ["star_hotel"],
        },
        "selected_transport": "train",
        "selected_transport_legs": ["天津→合肥 G1"],
        "leg_selections": {"天津→合肥": "G1"},
        "leg_prices": {"天津→合肥": 300},
        "selected_accommodation_types": ["star_hotel"],
        "selected_hotels": [
            "合肥（2026-11-27 至 2026-11-29）：甲酒店，500元/晚，总价 1000元",
            "上海（2026-11-29 至 2026-12-01）：乙酒店，800元/晚，总价 1600元",
        ],
        "stay_prices": {"合肥": 500, "上海": 800},
        "itinerary_body": [{"day": 1}],
        "budget": {"total": 6000},
    }


class FakeAgent:
    def __init__(self, state: dict):
        self.state = state
        self.calls: list[dict] = []

    async def aupdate_state(self, _config, update):
        self.calls.append(deepcopy(update))
        self.state.update(update)


@pytest.mark.asyncio
async def test_cross_step_transport_switch_is_atomic_and_clears_old_train_state():
    state = base_state("accommodation_planning")
    agent = FakeAgent(state)
    result = await apply_replan_request(agent, {}, state, "重新选交通，这次改成航班")

    assert result.wrote and result.target_step == "transport_planning"
    assert len(agent.calls) == 1
    update = agent.calls[0]
    assert update["current_step"] == "transport_planning"
    assert update["user_requirement"]["transport_types"] == ["flight"]
    assert update["selected_transport"] is None
    assert update["selected_hotels"] is None
    assert update["itinerary_body"] == CLEAR
    assert update["replan_backup"]["selected_transport"] == "train"


@pytest.mark.asyncio
async def test_cheaper_lodging_uses_confirmed_price_as_strict_baseline():
    state = base_state()
    agent = FakeAgent(state)
    result = await apply_replan_request(agent, {}, state, "酒店太贵了，换便宜点")

    prefs = agent.calls[0]["accommodation_search_preferences"]
    assert prefs["source"] == "explicit_user_replan"
    assert result.target_step == "accommodation_planning"
    assert agent.calls[0]["user_requirement"]["accommodation_types"] == ["economy_hotel"]
    assert prefs["cities"]["合肥"]["price_max"] < 500
    assert prefs["cities"]["上海"]["price_max"] < 800
    assert agent.calls[0]["replan_backup"]["stay_prices"] == {"合肥": 500, "上海": 800}


@pytest.mark.asyncio
async def test_better_lodging_honors_explicit_price_cap():
    state = base_state()
    state["user_requirement"]["accommodation_types"] = ["economy_hotel"]
    agent = FakeAgent(state)
    await apply_replan_request(agent, {}, state, "酒店可以再好一点，但每晚不要超过800元")

    update = agent.calls[0]
    assert update["user_requirement"]["accommodation_types"] == ["star_hotel"]
    assert update["accommodation_search_preferences"]["default"] == {
        "type": "star_hotel", "direction": "better", "price_max": 800.0, "star_min": 4.5,
    }


@pytest.mark.asyncio
async def test_city_specific_price_change_leaves_other_city_untouched():
    state = base_state()
    agent = FakeAgent(state)
    await apply_replan_request(agent, {}, state, "合肥酒店每晚不超过300元，上海保持不变")

    prefs = agent.calls[0]["accommodation_search_preferences"]
    assert prefs["affected_cities"] == ["合肥"]
    assert prefs["cities"]["合肥"]["price_max"] == 300
    assert "上海" not in prefs["cities"]


def test_contextual_short_reply_and_supported_tags_are_parsed():
    state = base_state("accommodation_planning")
    assert parse_accommodation_intent(state, "便宜点").direction == "cheaper"
    intent = parse_accommodation_intent(state, "换成地铁附近、可以免费取消的酒店")
    assert intent.required_tags == ("免费取消",)
    assert intent.unsupported_filters == ("位置/距离",)


def test_comfort_and_luxury_are_distinct_replan_types():
    state = base_state("accommodation_planning")
    assert parse_accommodation_intent(state, "换成舒适型酒店").accommodation_type == "comfort_hotel"
    assert parse_accommodation_intent(state, "换成高端豪华酒店").accommodation_type == "star_hotel"


@pytest.mark.asyncio
async def test_restore_recovers_exact_backup_in_one_update():
    state = base_state("accommodation_planning")
    original = base_state("budget_summarization")
    state["replan_backup"] = deepcopy(original)
    agent = FakeAgent(state)
    result = await apply_replan_request(agent, {}, state, "恢复原方案")

    assert result.wrote and result.target_step == "budget_summarization"
    assert agent.calls[0]["selected_hotels"] == original["selected_hotels"]
    assert agent.calls[0]["replan_backup"] is None


def test_train_times_are_never_parsed_as_hotel_price_range():
    text = (
        "我已按卡片选定全部车次：北京→天津 C2555 06:37-07:14 二等座54.5元；"
        "天津→上海 G17 13:33-17:35 二等座642元。请继续为我推荐住宿。"
    )
    assert _price_bounds(text) == (None, None)
    assert not parse_accommodation_intent(base_state("accommodation_planning"), text).requested


def test_hotel_price_ranges_require_price_semantics():
    assert _price_bounds("酒店每晚300-500元") == (300.0, 500.0)
    assert _price_bounds("预算调整为300～500元/晚") == (300.0, 500.0)
    assert _price_bounds("住宿预算500元以内") == (None, 500.0)
    assert _price_bounds("每晚不低于300元") == (300.0, None)
    assert _price_bounds("车次时间13:33-17:35") == (None, None)


def test_trip_budget_is_never_parsed_as_nightly_hotel_price():
    form_text = (
        "我想去天津、上海旅行，请帮我规划行程。\n"
        "- 预算：每人3000-8000元\n"
        "- 酒店偏好：舒适型\n"
        "- 每站天数：天津2天、上海3天"
    )
    assert _price_bounds(form_text) == (None, None)


def test_fresh_form_reset_clears_old_planning_outputs():
    update = fresh_form_reset_update()
    assert update["current_step"] == "requirement_collection"
    assert update["user_requirement"] is None
    assert update["selected_destination"] is None
    assert update["selected_transport"] is None
    assert update["selected_hotels"] is None
    assert update["itinerary_body"] == CLEAR
    assert update["budget"] == CLEAR
    assert update["pending_destination"] is None
    assert update["replan_backup"] is None


@pytest.mark.asyncio
async def test_complete_form_resets_old_checkpoint_and_never_runs_replan():
    state = base_state("budget_summarization")
    agent = FakeAgent(state)
    assert await reset_for_form_submission(agent, {}, state)
    assert agent.calls[0]["current_step"] == "requirement_collection"

    result = await apply_replan_request(
        agent, {}, state,
        "预算：每人3000-8000元；酒店偏好：舒适型",
        form_submission=True,
    )
    assert not result.wrote
    assert len(agent.calls) == 1


@pytest.mark.asyncio
async def test_internal_card_resume_message_never_mutates_replan_state():
    state = base_state("accommodation_planning")
    agent = FakeAgent(state)
    result = await apply_replan_request(
        agent, {}, state,
        "我已按卡片选定全部车次：北京→天津 C2555 06:37-07:14。请继续为我推荐住宿。",
    )
    assert not result.wrote and agent.calls == []


