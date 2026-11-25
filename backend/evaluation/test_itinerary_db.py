"""线上行程质检入口

跑法：uv run pytest evaluation/test_itinerary_db.py -v
从 ItineraryPlans 表拉取最近 N 份真实落库行程，逐份跑三维度 GEval；
库里无数据时跳过（不误报）。与 test_itinerary.py 互补：
- test_itinerary.py：静态样本校准裁判判别力（正反样本）；
- test_itinerary_db.py：线上产出行程质量门禁（全 positive 断言）。
"""
import asyncio  # asyncio：换事件循环
import os  # os：判断操作系统

# Windows 下 Selector 事件循环（与 app/run.py、其他评测入口一致）
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # Windows 要换事件循环

import pytest  # 测试框架

from evaluation.itinerary_db import fetch_itinerary_cases  # 从库里取用例
from app.services.quality_check_service import build_itinerary_metrics  # 和在线质检同一套裁判

# 质检阈值与线上行程数量上限（每份 3 次裁判调用，控制时长）
THRESHOLD = 0.5
MAX_PLANS = 3  # 最多评几份

def test_online_itinerary_quality() -> None:  # 线上行程评测
    """线上质检：每份真实落库行程三维度必须全部达标

    查库放在测试函数里、而不是模块导入时：
    - 以前 `_CASES = fetch_itinerary_cases(...)` 在 pytest 收集期执行，数据库没起就直接
      让整个文件收集失败（ERROR，红色），CI 上没有数据库时评测根本跑不起来；
    - 现在数据库不可用、或者库里没有落库行程，都是 skip（黄色跳过），
      不阻塞其它评测，也不会被误判成「代码改坏了」。
    """
    try:  # 数据库可能没起
        cases = fetch_itinerary_cases(limit=MAX_PLANS)  # 运行期才查库
    except Exception as exc:  # 连不上数据库
        pytest.skip(f"数据库不可用，跳过线上质检：{type(exc).__name__}: {exc}")
    if not cases:  # 库是空的
        pytest.skip("ItineraryPlans 表中无落库行程，跳过线上质检")

    from deepeval.test_case import LLMTestCase  # 放函数里 import

    for case in cases:  # 一条一条评
        test_case = LLMTestCase(  # 建评测用例
            input=case["input"],  # 需求
            actual_output=case["actual_output"],  # 实际输出
        )  # 用例写完了

        scores = {}  # 每项分数
        reasons = []  # 不及格的理由
        # 本入口的源料来自 plan_to_text（结构化清单，无预算字段），
        # 故 require_budget=False——否则"完整性"维度会因恒缺预算而系统性扣分、误报质量不达标
        for metric in build_itinerary_metrics(threshold=THRESHOLD, require_budget=False):
            metric.measure(test_case)  # 让裁判打分
            scores[metric.name] = metric.score  # 记分数
            if metric.score < THRESHOLD:  # 不及格
                reasons.append(f"{metric.name}: {metric.reason}")  # 记下理由

        # 线上产出全部按正样本断言：任一维度不达标即质检失败
        low = {k: v for k, v in scores.items() if v < THRESHOLD}
        assert not low, f"{case['note']} 未达质检标准 {low}\n{chr(10).join(reasons)}"