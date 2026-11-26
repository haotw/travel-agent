"""L3：通道级评测（真模型）

和 test_router.py 的区别：
- test_router.py 只断 planning + skills（路由器自己的输出）；
- 这里走一遍真正的分流（services/turn_plan.plan_turn），断"最终走哪条通道"，
  并输出混淆矩阵——这就是"通道命中率"的来源。

跑法：uv run pytest evaluation/test_channel.py -s   （-s 才能看到混淆矩阵）
注意：会调用真模型，约 2–3 分钟；天气/直查两条通道不打模型，直接命中。
"""
import asyncio  # asyncio：跑异步分流
import os  # os：Windows 事件循环

if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # 和项目其它入口一致

from app.config import settings  # 记录被测模型
from app.services.turn_plan import plan_turn  # 真正被测的分流
from evaluation.router_cases import CASES  # 带 channel 的用例

CHANNELS = ["direct", "weather", "lookup", "express", "agent", "chat"]  # 混淆矩阵的行列


def test_channel_accuracy():
    """逐条跑通道判定，打印混淆矩阵，任一错判即失败"""
    cases = [c for c in CASES if c.channel]  # 只跑标了 channel 的用例
    matrix = {expected: {actual: 0 for actual in CHANNELS} for expected in CHANNELS}  # 期望 × 实际
    wrong: list[str] = []  # 错判的明细
    for case in cases:  # 一条条跑
        plan = asyncio.run(plan_turn(case.msg, history=case.history or None, state=None))  # 真实分流
        matrix[case.channel][plan.channel] += 1  # 记进矩阵
        if plan.channel != case.channel:  # 判错了
            wrong.append(f"「{case.note}」{case.msg!r}：期望 {case.channel}，实际 {plan.channel}（{plan.reason}）")

    header = f"裁判模型: {settings.qwen_model_name} | 用例 {len(cases)} 条 | 命中 {len(cases) - len(wrong)}/{len(cases)}"
    widths = {c: 8 for c in CHANNELS}
    lines = [header, "期望\\实际".ljust(10) + "".join(c.ljust(widths[c]) for c in CHANNELS)]
    for expected in CHANNELS:  # 每行一个期望通道
        row = "".join(str(matrix[expected][actual]).ljust(widths[actual]) for actual in CHANNELS)
        lines.append(expected.ljust(10) + row)
    report = "\n".join(lines)
    print(report)  # -s 时直接看
    assert not wrong, report + "\n\n错判：\n" + "\n".join(wrong)  # 有错判就把矩阵和明细一起打出来
