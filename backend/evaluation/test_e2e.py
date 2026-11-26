"""端到端生成评测：真模型 + 假 MCP，跑完整行程生成，硬规则 + LLM 裁判双打分

跑法（在 backend 目录）：
    python -m pytest evaluation/test_e2e.py -q                 # 全部 10 条，约 35~40 分钟
    E2E_SET=smoke python -m pytest evaluation/test_e2e.py -q   # 只跑 3 条 smoke，约 10 分钟
    E2E_LIMIT=1 python -m pytest evaluation/test_e2e.py -q     # 只跑第一条，先验证环境

分数怎么来
----------
- 硬分（代码算，必须全 True）：行程是否交上、天数对不对、城市覆盖、每天有内容、
  预算合计是否等于分项之和、人均是否超预算；
- 软分（DeepSeek 裁判，0~1）：完整性、需求匹配度、真实性，和在线质检同一套判据。

结果写到 evaluation/e2e_metrics.json，供 compare_branches.py 对比分支。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from evaluation.e2e_cases import E2E_CASES
from evaluation.e2e_harness import run_case

OUT = Path(__file__).with_name("e2e_metrics.json")  # 本文件的指标输出
RESULTS: list[dict] = []  # 每条用例跑完的记录，sessionfinish 时统一写盘


def selected_cases() -> list[dict]:
    """E2E_SET=smoke 只跑 3 条 smoke；E2E_LIMIT=N 再截前 N 条，方便先验证环境"""
    kind = os.environ.get("E2E_SET", "full")
    cases = [c for c in E2E_CASES if kind == "full" or c.get("set") == "smoke"]
    limit = os.environ.get("E2E_LIMIT")
    if limit:
        cases = cases[: int(limit)]
    return cases


def _budget_sum(budget: dict) -> tuple[float, float]:
    """返回 (总计, 分项之和)"""
    total = float(budget.get("total") or 0)
    parts = sum(
        float(budget.get(name) or 0)
        for name in ("transport", "accommodation", "food", "attractions", "misc")
    )
    return total, parts


def hard_checks(case: dict, result: dict) -> dict[str, bool]:
    """确定性校验：不调 LLM，能写成断言的都在这"""
    expect = case["expect"]
    req = result["state"]["user_requirement"]
    body = result["state"]["itinerary_body"] or []
    budget = result["state"]["budget"] or {}
    total, parts = _budget_sum(budget)

    adults = int(req.get("adult_count") or 1)
    children = int(req.get("children_count") or 0)
    people = max(1, adults + children)
    per_person = total / people if total else 0

    cities = set(expect["cities"])
    body_cities = {str(day.get("city") or "") for day in body}

    # 每天的四个时段：至少一个时段有内容（交通日允许部分时段空着）
    day_has_content = [
        any(day.get(key) for key in ("morning", "noon", "afternoon", "evening"))
        for day in body
    ]

    return {
        "no_error": not result["error"],
        "itinerary_ready": bool(result["itinerary_ready"]),
        "day_count": len(body) == expect["days"],
        "city_coverage": cities <= body_cities,
        "every_day_has_content": bool(body) and all(day_has_content),
        "budget_sum_consistent": total > 0 and abs(total - parts) <= 1.0,
        "per_person_within_budget": per_person <= expect["max_per_person"] * 1.05,
    }


def soft_scores(case: dict, result: dict) -> dict[str, float]:
    """LLM 裁判打分：完整性 / 需求匹配度 / 真实性，0~1"""
    if result["error"] or not result["text"].strip():
        return {}

    from deepeval.test_case import LLMTestCase

    from app.services.quality_check_service import build_itinerary_metrics

    req = case["state"]["user_requirement"]
    input_text = (
        f"我想去{req['destination']}旅行，出发地{req['departure_city']}，"
        f"{req['travel_days']}天，{req['adult_count']}个大人"
        + (f"{req['children_count']}个小孩" if req.get("children_count") else "")
        + f"，预算人均{int(req['budget_max'])}元，坐高铁"
        + f"，住宿{req['accommodation_types'][0]}，喜欢{req['travel_styles'][0]}"
    )
    test_case = LLMTestCase(input=input_text, actual_output=result["text"])

    # 端到端拿的是渲染后的 Markdown 正文（带预算表），所以 require_budget=True
    scores: dict[str, float] = {}
    for metric in build_itinerary_metrics(threshold=0.5, require_budget=True):
        try:
            metric.measure(test_case)
        except Exception as exc:  # 裁判偶发返回空/超时，重试一次再判失败
            print(f"  [裁判重试] {metric.name}: {type(exc).__name__}: {exc}")
            metric.measure(test_case)
        scores[metric.name] = round(float(metric.score), 4)
    return scores


@pytest.mark.parametrize("case", selected_cases(), ids=[c["id"] for c in selected_cases()])
def test_e2e_itinerary(case: dict) -> None:
    """一条端到端用例：真模型生成 → 硬校验 → LLM 打分"""
    result = asyncio.run(run_case(case))
    hard = hard_checks(case, result)
    soft = soft_scores(case, result)

    # 软分门禁用均分：换裁判模型后绝对分数不可比，单维度低只警告，不直接判失败
    avg = round(sum(soft.values()) / len(soft), 4) if soft else 0.0
    low = {name: score for name, score in soft.items() if score < 0.5}
    passed = (
        not result["error"]
        and all(hard.values())
        and bool(soft)
        and avg >= 0.5
    )
    RESULTS.append(
        {
            "id": case["id"],
            "note": case["note"],
            "passed": passed,
            "seconds": result["seconds"],
            "error": result["error"],
            "hard": hard,
            "soft": soft,
            "soft_avg": avg,
            "soft_low": low,
            "text_chars": len(result["text"] or ""),
            "text_head": (result["text"] or "")[:400],
        }
    )
    # 每条跑完立刻落盘：pytest 可能把模块导成 test_e2e，sessionfinish 里
    # from evaluation.test_e2e 拿到的是另一个实例，RESULTS 是空的
    write_metrics()
    print(f"\n[{case['id']}] hard={hard} soft={soft} avg={avg} seconds={result['seconds']}")

    assert not result["error"], f"{case['id']} 运行报错：{result['error']}"
    assert all(hard.values()), f"{case['id']} 硬校验未过：{hard}"
    assert soft, f"{case['id']} 没生成正文，无法打分"
    if low:
        print(f"  [软分偏低] {case['id']}: {low}")
    assert avg >= 0.5, f"{case['id']} 软分均分未达标：avg={avg} {soft}"


def write_metrics() -> None:
    """把本轮结果写到 JSON；compare_branches.py 读它做分支对比"""
    if not RESULTS:
        return
    OUT.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
