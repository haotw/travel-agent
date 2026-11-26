"""混合交通的端到端测试：交通步应该同时推高铁和航班两张卡片

场景：北京 → 上海 → 苏州 → 北京，默认高铁，只有「上海→苏州」改成航班。
期望：
1. 推两张卡片（train_multi_segment + flight_multi_segment）；
2. 状态停在 transport_planning（还没提交，不能提前推进）；
3. 用户的 leg_modes 被保留。

数据用假 MCP（固定车次/航班），模型真调用。
"""
import asyncio
import json
from pathlib import Path

from evaluation.e2e_harness import fresh_thread, patch_offline, seed

OUT = Path(__file__).with_name("e2e_mixed_metrics.json")


class _CollectStream:
    def __init__(self) -> None:
        self.events: list = []

    def push(self, event) -> None:
        self.events.append(event)


def _state() -> dict:
    return {
        "current_step": "transport_planning",
        "selected_destination": "上海、苏州",
        "user_requirement": {
            "departure_city": "北京",
            "destination": "上海、苏州",
            "departure_date": "2026-12-01",
            "travel_days": 4,
            "adult_count": 2,
            "children_count": 0,
            "budget_min": 2000,
            "budget_max": 6000,
            "budget_level": "comfort",
            "travel_styles": ["culture"],
            "special_needs": None,
            "transport_types": ["train"],
            "food_preferences": ["specialty"],
            "accommodation_types": ["economy_hotel"],
            "city_stays": [],
        },
        "auto_confirm": False,
        # 北京→上海 改航班（两个城市都有机场），其余两段继承默认高铁
        "leg_modes": {"北京→上海": "flight"},
    }


async def _run(state: dict, name: str = "mixed", content: str = "继续") -> dict:
    patch_offline()
    from app.agents.handoffs.travel_agent import create_travel_agent
    from app.services.chat_stream_executor import execute_turn

    conv = fresh_thread(name)
    await seed(conv, state)

    stream = _CollectStream()
    error = ""
    try:
        await asyncio.wait_for(
            execute_turn("e2e-mixed", conv, content, True, stream),
            timeout=300,
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    skills = [
        (event.get("content") or {}).get("skill_name")
        for event in stream.events
        if event.get("role") == "skill_ui"
    ]
    snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
    values = dict(snap.values or {})
    return {
        "error": error,
        "skills": skills,
        "current_step": values.get("current_step"),
        "leg_modes": values.get("leg_modes"),
        "leg_selections": values.get("leg_selections"),
    }


def test_mixed_transport_cards() -> None:
    result = asyncio.run(_run(_state()))
    passed = (
        not result["error"]
        and "train_multi_segment" in result["skills"]
        and "flight_multi_segment" in result["skills"]
        and result["current_step"] == "transport_planning"
        and (result["leg_modes"] or {}).get("北京→上海") == "flight"
    )
    OUT.write_text(
        json.dumps([{**result, "passed": passed}], ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"\n[mixed] {result}")

    assert not result["error"], result["error"]
    assert "train_multi_segment" in result["skills"], result["skills"]
    assert "flight_multi_segment" in result["skills"], result["skills"]
    assert result["current_step"] == "transport_planning", result["current_step"]
    assert (result["leg_modes"] or {}).get("北京→上海") == "flight", result["leg_modes"]


def test_partial_flight_downgrade() -> None:
    """混合交通里某段航班不可达（苏州没机场）：只降级那段，别的航班段保留"""
    state = _state()
    state["leg_modes"] = {"北京→上海": "flight", "上海→苏州": "flight"}

    result = asyncio.run(_run(state, "mixed-partial"))
    print(f"\n[partial] {result}")

    assert not result["error"], result["error"]
    # 苏州那段降级成高铁，北京→上海 仍然是航班
    assert (result["leg_modes"] or {}).get("北京→上海") == "flight", result["leg_modes"]
    assert (result["leg_modes"] or {}).get("上海→苏州") == "train", result["leg_modes"]
    assert "flight_multi_segment" in result["skills"], result["skills"]
    assert result["current_step"] == "transport_planning", result["current_step"]


def test_mixed_auto_select() -> None:
    """混合 + 自动确认：代码逐种代选，全选完后直接推进住宿，不推卡片"""
    state = _state()
    state["auto_confirm"] = True

    result = asyncio.run(_run(state, "mixed-auto"))
    print(f"\n[auto] {result}")

    assert not result["error"], result["error"]
    assert result["current_step"] == "accommodation_planning", result["current_step"]
    assert len(result["leg_selections"] or {}) == 3, result["leg_selections"]
    assert (result["leg_modes"] or {}).get("北京→上海") == "flight", result["leg_modes"]
    assert "train_multi_segment" not in result["skills"], result["skills"]


def test_switch_train_to_flight() -> None:
    """整趟从高铁改成航班：要清掉旧的 leg_modes，不能还推高铁卡片"""
    state = _state()
    state["selected_destination"] = "上海"
    state["user_requirement"]["departure_city"] = "天津"
    state["user_requirement"]["destination"] = "上海"
    state["user_requirement"]["transport_types"] = ["train"]
    state["selected_transport"] = "train"
    state["leg_modes"] = {"天津→上海": "train", "上海→天津": "train"}
    state["auto_confirm"] = False

    result = asyncio.run(_run(state, "switch-flight", "换交通方式，我想改成飞机去上海"))
    print(f"\n[switch] {result}")

    assert not result["error"], result["error"]
    assert "flight_multi_segment" in result["skills"], result["skills"]
    assert "train_multi_segment" not in result["skills"], result["skills"]
