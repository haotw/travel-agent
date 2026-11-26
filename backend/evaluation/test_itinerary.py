"""行程质量评测入口

跑法：uv run pytest evaluation/test_itinerary.py -v
（每条样本 × 3 个 GEval 维度，当前 6 条样本 = 18 次 LLM 裁判调用，裁判温度 0，约 2 分钟）

双模式断言：
- 正样本（positive=True）：三维度分数全部 ≥ 阈值（行程质量合格）；
- 反样本（positive=False）：至少一个维度分数 < 阈值（裁判能识别出质量问题）。
裁判走 EVAL_MODEL_NAME（默认 deepseek-flash，和主对话的千问不同族），既评行程也校验裁判本身的判别力。
换裁判模型后，正/反样本的分数分布会变，建议先跑一遍确认阈值 0.5 仍然合适。
"""
import asyncio  # asyncio：换事件循环
import os  # os：判断操作系统

# Windows 下 Selector 事件循环（与 app/run.py、test_router.py 一致）
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # Windows 要换事件循环

from deepeval.test_case import LLMTestCase  # 一条评测用例

import pytest  # 测试框架

from evaluation.itinerary_cases import ITINERARY_CASES  # 行程样本
from app.services.quality_check_service import build_itinerary_metrics  # 和在线质检同一套裁判

# 质量达标阈值：GEval 分数 0~1，≥0.5 视为该维度合格
THRESHOLD = 0.5


@pytest.mark.parametrize(  # 每条样本跑一遍
    "case", ITINERARY_CASES, ids=[c["note"] for c in ITINERARY_CASES]  # 名字用备注
)  # 参数写完了
def test_itinerary_quality(case: dict):  # 一条行程评测
    """行程质量评测：需求清单 → 行程正文，三维度 GEval 评分后按模式断言"""
    test_case = LLMTestCase(  # 建评测用例
        input=case["input"],  # 需求
        actual_output=case["actual_output"],  # 行程正文
    )  # 用例写完了

    # 同步测量三维度分数（GEval 内部调用 Qwen 裁判并给出理由）
    metrics = build_itinerary_metrics(threshold=THRESHOLD)
    scores = {}  # 每项分数
    for metric in metrics:  # 每个维度
        metric.measure(test_case)  # 让裁判打分
        scores[metric.name] = metric.score  # 记分数

    if case["positive"]:  # 正样本：全部维度达标
        # 正样本：所有维度都必须达标，否则行程质量不合格
        low = {k: v for k, v in scores.items() if v < THRESHOLD}
        # 正样本：不能有不及格的维度
        assert not low, f"正样本存在不达标维度: {low}（理由: {[m.reason for m in metrics if m.score < THRESHOLD]}）"
    else:  # 反样本
        # 反样本：至少一个维度被裁判打出低分，证明质量问题可被自动识别
        caught = {k: v for k, v in scores.items() if v < THRESHOLD}  # 反样本：至少一个维度被抓住
        assert caught, f"反样本未被裁判识别（全部维度达标）: {scores}"  # 反样本：至少一项被裁判抓住，否则说明裁判不准