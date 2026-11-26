"""重选/回退的端到端测试：真模型 + 假 MCP，检查状态而不是行程质量

跑法（在 backend 目录）：
    python -m pytest evaluation/test_e2e_replan.py -q
    REPLAN_ONLY=replan_hotel_cheaper python -m pytest evaluation/test_e2e_replan.py -q

和 test_e2e.py 的区别：
- 那边 seed 到行程步，让模型生成行程，打分；
- 这边 seed 到已确认状态，发一句改需求的话，检查：
  current_step 对不对、新条件写没写、该清的清没清、该留的留没留。
另外多一条「重复提交同一张高铁卡片」，检查第二次不重复推进。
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


def hard_checks(case: dict, result: dict) -> dict[str, bool]:
    """按用例里写的 expect 逐项检查"""
    expect = case["expect"]
    values = result["values"]
    req = values.get("user_requirement") or {}

    checks: dict[str, bool] = {"no_error": not result["error"]}
    checks["current_step"] = values.get("current_step") == expect["current_step"]

    if "transport_types" in expect:
        checks["transport_types"] = list(req.get("transport_types") or []) == expect["transport_types"]

    if "travel_days" in expect:
        checks["travel_days"] = int(req.get("travel_days") or 0) == expect["travel_days"]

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


async def _duplicate_submit_check() -> dict:
    """同一张高铁卡片提交两次：第二次不能重复推进"""
    patch_offline()
    from app.agents.handoffs.travel_agent import create_travel_agent
    from app.capabilities.train_multi_segment.train_agent_tool import get_cached_payload
    from app.capabilities.train_multi_segment.train_flow import apply_train_selection, emit_train_skill_ui
    from app.capabilities.train_multi_segment.train_skill_schema import TrainSubmitPayload
    from evaluation.e2e_replan_cases import _booked_state

    conv = fresh_thread("dup-train")
    state = _booked_state("transport_planning")
    # 清掉已选，变成「卡片刚发出去、等提交」的状态
    state["selected_transport_legs"] = []
    state["leg_selections"] = {}
    state["leg_prices"] = {}
    await seed(conv, state)

    stream = _CollectStream()
    _payload, status = await emit_train_skill_ui(stream, conv, state)
    cached = get_cached_payload(conv)
    if status != "pushed" or cached is None:
        return {"skipped": True, "status": status}

    segs = [
        {"segment_id": seg.segment_id, "option_id": seg.train_list[0].option_id}
        for seg in cached.segments
        if seg.train_list
    ]
    if len(segs) != len(cached.segments):  # 有段没车，提交会 INCOMPLETE，测不了幂等
        return {"skipped": True, "status": "some segment has no train"}

    payload = TrainSubmitPayload.model_validate({"segments": segs})

    async def read_step() -> str | None:
        snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
        return (snap.values or {}).get("current_step")

    first = await apply_train_selection(conv, payload)
    step1 = await read_step()
    second = await apply_train_selection(conv, payload)
    step2 = await read_step()

    return {
        "skipped": False,
        "first_ok": first.ok,
        "first_step": step1,
        "second_ok": second.ok,
        "second_code": second.code,
        "second_step": step2,
        # 第一次推进到住宿步；第二次只能停在同一处，不能又推进一次
        "advance_once": step1 == "accommodation_planning" and step2 == step1,
    }


async def _duplicate_hotel_check() -> dict:
    """同一张住宿卡片提交两次：第二次不能再推进"""
    patch_offline()
    from app.agents.handoffs.travel_agent import create_travel_agent
    from app.capabilities.hotel_multi_segment.hotel_agent_tool import get_cached_payload
    from app.capabilities.hotel_multi_segment.hotel_flow import apply_hotel_selection, emit_hotel_skill_ui
    from app.capabilities.hotel_multi_segment.hotel_skill_schema import HotelMultiSegmentSubmitPayload
    from evaluation.e2e_replan_cases import _booked_state

    conv = fresh_thread("dup-hotel")
    state = _booked_state("accommodation_planning")
    state["selected_hotels"] = []
    state["stay_prices"] = {}
    await seed(conv, state)

    stream = _CollectStream()
    _payload, status = await emit_hotel_skill_ui(stream, conv, state)
    cached = get_cached_payload(conv)
    if status != "pushed" or cached is None:
        return {"skipped": True, "status": status}

    segs = []
    for seg in cached.segments:
        if seg.hotel_list:  # 有真实门店就选第一家
            segs.append({"segment_id": seg.segment_id, "mode": "hotel", "hotel_id": seg.hotel_list[0].hotel_id})
        elif seg.brand_list:  # 只有品牌兜底就选第一个品牌
            segs.append({"segment_id": seg.segment_id, "mode": "brand", "brand_id": seg.brand_list[0].brand_id})
        else:
            return {"skipped": True, "status": "segment has no candidate"}

    payload = HotelMultiSegmentSubmitPayload.model_validate({"segments": segs})

    async def read_step() -> str | None:
        snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
        return (snap.values or {}).get("current_step")

    first = await apply_hotel_selection(conv, payload)
    step1 = await read_step()
    second = await apply_hotel_selection(conv, payload)
    step2 = await read_step()

    return {
        "skipped": False,
        "first_ok": first.ok,
        "first_step": step1,
        "second_ok": second.ok,
        "second_code": second.code,
        "second_step": step2,
        "advance_once": step1 != "accommodation_planning" and step2 == step1,
    }


async def _run_all() -> tuple[list[tuple[dict, dict]], dict, dict]:
    """所有用例共享一个事件循环

    每条 asyncio.run 都新建循环时，InMemorySaver / httpx client 会绑在旧循环上，
    连续跑几条后 await 就卡住（CPU 几乎不动、也没有网络连接）。
    想只跑一条时设 REPLAN_ONLY=<用例 id>。
    """
    only = os.environ.get("REPLAN_ONLY")
    pairs: list[tuple[dict, dict]] = []
    for case in REPLAN_CASES:
        if only and case["id"] != only:
            continue
        pairs.append((case, await run_replan_case(case)))
    duplicate_train = {} if only else await _duplicate_submit_check()
    duplicate_hotel = {} if only else await _duplicate_hotel_check()
    return pairs, duplicate_train, duplicate_hotel


def test_e2e_replan() -> None:
    pairs, duplicate, duplicate_hotel = asyncio.run(_run_all())
    assert pairs, "REPLAN_ONLY 没匹配到任何用例"

    failures: list[str] = []
    for case, result in pairs:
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

        if result["error"]:
            failures.append(f"{case['id']} 运行报错：{result['error']}")
        elif not passed:
            failures.append(f"{case['id']} 校验未过：{hard}")

    if duplicate and not duplicate.get("skipped"):
        passed = bool(duplicate.get("advance_once"))
        RESULTS.append({
            "id": "duplicate_train_submit",
            "note": "同一张高铁卡片提交两次",
            "passed": passed,
            "error": "",
            "hard": {"advance_once": passed},
            "step": duplicate.get("second_step"),
            "text_head": "",
        })
        write_metrics()
        print(f"\n[duplicate_train_submit] {duplicate}")
        if not passed:
            failures.append(f"duplicate_train_submit 重复提交推进了不止一次：{duplicate}")
    elif duplicate:
        print(f"\n[duplicate_train_submit] skipped: {duplicate.get('status')}")

    if duplicate_hotel and not duplicate_hotel.get("skipped"):
        passed = bool(duplicate_hotel.get("advance_once"))
        RESULTS.append({
            "id": "duplicate_hotel_submit",
            "note": "同一张住宿卡片提交两次",
            "passed": passed,
            "error": "",
            "hard": {"advance_once": passed},
            "step": duplicate_hotel.get("second_step"),
            "text_head": "",
        })
        write_metrics()
        print(f"\n[duplicate_hotel_submit] {duplicate_hotel}")
        if not passed:
            failures.append(f"duplicate_hotel_submit 重复提交推进了不止一次：{duplicate_hotel}")
    elif duplicate_hotel:
        print(f"\n[duplicate_hotel_submit] skipped: {duplicate_hotel.get('status')}")

    assert not failures, "\n".join(failures)


def write_metrics() -> None:
    if not RESULTS:
        return
    OUT.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
