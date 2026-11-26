"""重选/回退的端到端测试：真模型 + 假 MCP，检查状态而不是行程质量

跑法（在 backend 目录）：
    python -m pytest evaluation/test_e2e_replan.py -q
    python -m pytest evaluation/test_e2e_replan.py -q -k replan_hotel_cheaper

和 test_e2e.py 的区别：
- 那边 seed 到行程步，让模型生成行程，打分；
- 这边 seed 到已确认状态，发一句改需求的话，检查：
  current_step 对不对、新条件写没写、该清的清没清、该留的留没留。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from evaluation.e2e_harness import fresh_thread, patch_offline, seed
from evaluation.e2e_replan_cases import REPLAN_CASES

OUT = Path(__file__).with_name("e2e_replan_metrics.json")
RESULTS: list[dict] = []


class _CollectStream:
    """只收集事件，不消费队列（execute_turn 只调用 push）"""

    def __init__(self) -> None:
        self.events: list = []

    def push(self, event) -> None:
        self.events.append(event)


async def run_replan_case(case: dict, timeout: float = 600.0) -> dict:
    """seed → 发一句改需求的话 → 读最终状态"""
    patch_offline()
    from app.agents.handoffs.travel_agent import create_travel_agent
    from app.services.chat_stream_executor import execute_turn

    conv = fresh_thread(case["id"])
    await seed(conv, case["state"])

    stream = _CollectStream()
    error = ""
    text, step = "", None
    try:
        text, step, _ready, _body = await asyncio.wait_for(
            execute_turn("e2e-replan", conv, case["user"], True, stream),
            timeout=timeout,
        )
    except asyncio.TimeoutError:  # 超时记失败，不让整批卡住
        error = f"TimeoutError: 超过 {timeout:.0f} 秒未完成"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
    values = dict(snap.values or {})
    return {
        "id": case["id"],
        "error": error,
        "text": text,
        "step": step,
        "events": stream.events,
        "values": values,
    }


def _had_skill(events: list, name: str) -> bool:
    """这一轮有没有推某种卡片"""
    return any(
        event.get("role") == "skill_ui"
        and (event.get("content") or {}).get("skill_name") == name
        for event in events
    )


def hard_checks(case: dict, result: dict) -> dict[str, bool]:
    """按用例里写的 expect 逐项检查"""
    expect = case["expect"]
    values = result["values"]
    req = values.get("user_requirement") or {}

    checks: dict[str, bool] = {"no_error": not result["error"]}
    checks["current_step"] = values.get("current_step") == expect["current_step"]

    if "transport_types" in expect:
        checks["transport_types"] = list(req.get("transport_types") or []) == expect["transport_types"]

    for name in expect.get("keep", []):
        checks[f"keep_{name}"] = values.get(name) not in (None, "", [], {})

    for name in expect.get("cleared", []):
        checks[f"cleared_{name}"] = values.get(name) in (None, "", [], {})

    if expect.get("accommodation_max_price_below"):
        prefs = values.get("accommodation_search_preferences") or {}
        default = prefs.get("default") or {}
        cities = prefs.get("cities") or {}
        checks["accommodation_max_price"] = bool(default.get("price_max")) or any(
            bool((city or {}).get("price_max")) for city in cities.values()
        )

    return checks


@pytest.mark.parametrize("case", REPLAN_CASES, ids=[c["id"] for c in REPLAN_CASES])
def test_e2e_replan(case: dict) -> None:
    result = asyncio.run(run_replan_case(case))
    hard = hard_checks(case, result)
    passed = all(hard.values())

    RESULTS.append({
        "id": case["id"],
        "note": case["note"],
        "passed": passed,
        "error": result["error"],
        "hard": hard,
        "step": result["step"],
        "text_head": (result["text"] or "")[:300],
    })
    write_metrics()
    print(f"\n[{case['id']}] hard={hard}")

    assert not result["error"], f"{case['id']} 运行报错：{result['error']}"
    assert passed, f"{case['id']} 校验未过：{hard}"


def write_metrics() -> None:
    if not RESULTS:
        return
    OUT.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
