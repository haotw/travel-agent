"""IP-007：自动确认快速通道同步时也必须清除旧规划状态。"""
import pytest

from app.core.state import CLEAR
from app.services.express_planning_service import ExpressRequirement, sync_express_state


class FakeAgent:
    def __init__(self):
        self.updates: list[dict] = []

    async def aupdate_state(self, _config, update):
        self.updates.append(update)


@pytest.mark.asyncio
async def test_express_sync_merges_fresh_form_reset(monkeypatch):
    agent = FakeAgent()

    async def fake_create_agent():
        return agent

    monkeypatch.setattr(
        "app.agents.handoffs.travel_agent.create_travel_agent", fake_create_agent,
    )
    req = ExpressRequirement(
        departure_city="北京",
        destination="天津、上海",
        departure_date="2026-11-28",
        travel_days=5,
        adult_count=2,
        children_count=0,
        budget_min=3000,
        budget_max=8000,
        auto_confirm=True,
        transport_types=["train"],
        food_preferences=["local"],
        accommodation_types=["comfort_hotel"],
        travel_styles=["food"],
        city_stays=[],
    )

    await sync_express_state("test-conversation", req, "测试回复", None)

    update = agent.updates[0]
    assert update["current_step"] == "budget_summarization"
    assert update["user_requirement"]["budget_min"] == 3000
    assert update["user_requirement"]["accommodation_types"] == ["comfort_hotel"]
    assert update["accommodation_search_preferences"] is None
    assert update["replan_backup"] is None
    assert update["pending_destination"] is None
    assert update["itinerary_body"] == CLEAR
