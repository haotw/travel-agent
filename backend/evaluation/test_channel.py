"""L3：通道级评测（真模型）

和 test_router.py 的区别：
- test_router.py 只断 planning + skills（路由器自己的输出）；
- 这里走一遍真正的分流（services/turn_plan.plan_turn），断"最终走哪条通道"，
  并输出混淆矩阵——这就是"通道命中率"的来源。

用例分两组：
- router_cases：首轮/单句，不带状态；
- midflow_cases：带 current_step，验证 V3（寒暄、中途短回答跳过路由）。

跑法：uv run pytest evaluation/test_channel.py -s   （-s 才能看到混淆矩阵）
注意：会调用真模型，约 2–3 分钟；天气/直查/lookup/寒暄/中途短句不打模型。
"""
import asyncio  # asyncio：跑异步分流
import os  # os：Windows 事件循环

if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # 和项目其它入口一致

from app.config import settings  # 记录被测模型
from app.services.turn_plan import plan_turn  # 真正被测的分流
from evaluation.midflow_cases import MIDFLOW_CASES  # 带会话状态的中途用例
from evaluation.router_cases import CASES  # 带 channel 的用例

CHANNELS = ["direct", "weather", "lookup", "express", "agent", "chat"]  # 混淆矩阵的行列


def _cases() -> list[tuple[str, list[str] | None, dict | None, dict | None, str, str]]:
    """合并两组用例：(消息, 历史, 状态, 表单, 期望通道, 说明)"""
    rows = [
        (c.msg, c.history or None, None, c.form, c.channel, c.note)
        for c in CASES if c.channel
    ]
    rows += [
        (c.msg, c.history or None, c.state or None, None, c.channel, c.note)
        for c in MIDFLOW_CASES if c.channel
    ]
    return rows


def test_channel_accuracy():
    """逐条跑通道判定，打印混淆矩阵，任一错判即失败"""
    cases = _cases()  # 用例
    matrix = {expected: {actual: 0 for actual in CHANNELS} for expected in CHANNELS}  # 期望 × 实际
    wrong: list[str] = []  # 错判的明细
    skipped_router = 0  # 没问模型就定了的条数（V3 的收益）
    for msg, history, state, form, expected, note in cases:  # 一条条跑
        plan = asyncio.run(plan_turn(msg, history=history, state=state, form=form))  # 真实分流
        matrix[expected][plan.channel] += 1  # 记进矩阵
        if not plan.reason.startswith("路由判为"):  # 没调模型，按确定性规则定的
            skipped_router += 1
        if plan.channel != expected:  # 判错了
            wrong.append(f"「{note}」{msg!r}：期望 {expected}，实际 {plan.channel}（{plan.reason}）")

    header = (f"裁判模型: {settings.qwen_model_name} | 用例 {len(cases)} 条 | "
              f"命中 {len(cases) - len(wrong)}/{len(cases)} | 未调模型 {skipped_router} 条")
    widths = {c: 8 for c in CHANNELS}
    lines = [header, "期望\\实际".ljust(10) + "".join(c.ljust(widths[c]) for c in CHANNELS)]
    for expected in CHANNELS:  # 每行一个期望通道
        row = "".join(str(matrix[expected][actual]).ljust(widths[actual]) for actual in CHANNELS)
        lines.append(expected.ljust(10) + row)
    report = "\n".join(lines)
    print(report)  # -s 时直接看
    assert not wrong, report + "\n\n错判：\n" + "\n".join(wrong)  # 有错判就把矩阵和明细一起打出来
