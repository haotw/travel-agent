"""技能状态条必须来自状态机真实步骤，不能预告未来步骤。"""

import asyncio

from app.services.chat_stream_executor import _status_for_step
from app.services.turn_plan import plan_turn


def test_form_entry_goes_agent_without_preannouncing_future_steps():
    # 表单入口不预告交通/酒店：分流只给通道，状态条由状态机真实步骤推
    plan = asyncio.run(plan_turn("提交表单", form={"transport_types": ["train"]}))
    assert plan.channel == "agent"


def test_status_uses_current_requirement_step_at_form_entry():
    status = _status_for_step("requirement_collection", {})
    assert status == {
        "skill_name": "requirement_collection",
        "title": "需求整理",
        "desc": "读取并校验本次出行需求",
    }


def test_transport_status_uses_actual_selected_mode():
    status = _status_for_step("transport_planning", {
        "user_requirement": {"transport_types": ["train"]},
    })
    assert status["skill_name"] == "train_query"
    assert status["title"] == "高铁查询"


def test_confirmed_destination_can_advance_status_to_transport():
    before = _status_for_step("destination_recommendation", {})
    after = _status_for_step("transport_planning", {
        "user_requirement": {"transport_types": ["flight"]},
    })
    assert before["title"] == "目的地推荐"
    assert after["title"] == "航班查询"
