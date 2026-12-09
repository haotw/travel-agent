"""V3 对照实验：中途短句"走路由" vs "直接判延续"

跑法（backend 目录下）：
    uv run python -m evaluation.bench_router

对每条中途用例跑两遍：
- V0 旧行为：照旧调 chat_route_safe，把 planning 映射成通道；
- V3 新行为：调 plan_turn，短句/寒暄直接定，长句仍走路由。
输出每条的通道和耗时，以及两种方式的均值/最大值和"误判数"。
注意：会调用真模型；用例少，一次约 1 分钟。
"""
import asyncio
import os
import statistics
import time

if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from app.agents.routers.chat_router import chat_route_safe  # V0：现状（只问模型）
from app.services.turn_plan import plan_turn  # V3：确定性分流
from evaluation.midflow_cases import MIDFLOW_CASES  # 带状态的中途用例

CASES = [c for c in MIDFLOW_CASES if c.channel in ("agent", "chat")]  # 不含天气/lookup 门禁类


async def _v0(case) -> tuple[str, float]:  # 旧行为：每条都问模型
    t0 = time.perf_counter()
    result = await chat_route_safe(case.msg, history=case.history or None, state=case.state or None)
    channel = "agent" if result.is_itinerary_planning else "chat"
    return channel, time.perf_counter() - t0


async def _v3(case) -> tuple[str, float]:  # 新行为：短句/寒暄直接定
    t0 = time.perf_counter()
    plan = await plan_turn(case.msg, history=case.history or None, state=case.state or None)
    return plan.channel, time.perf_counter() - t0


async def main():
    rows = []  # (用例, V0通道, V0耗时, V3通道, V3耗时)
    for case in CASES:
        c0, t0 = await _v0(case)
        c3, t3 = await _v3(case)
        rows.append((case, c0, t0, c3, t3))

    print(f"{'用例':<16}{'V0 通道':<10}{'V0 耗时':<10}{'V3 通道':<10}{'V3 耗时':<10}期望")
    for case, c0, t0, c3, t3 in rows:
        print(f"{case.msg:<16}{c0:<10}{t0:<10.2f}{c3:<10}{t3:<10.2f}{case.channel}")

    def stat(values):
        return f"均值 {statistics.mean(values):.2f}s / 最大 {max(values):.2f}s"

    v0_times = [r[2] for r in rows]
    v3_times = [r[4] for r in rows]
    v0_wrong = sum(1 for r in rows if r[1] != r[0].channel)
    v3_wrong = sum(1 for r in rows if r[3] != r[0].channel)
    print(f"\nV0（全走路由）：{stat(v0_times)}，错判 {v0_wrong}/{len(rows)}")
    print(f"V3（中途短句跳过）：{stat(v3_times)}，错判 {v3_wrong}/{len(rows)}")
    print(f"跳过模型的条数：{sum(1 for r in rows if r[4] < 0.05)}/{len(rows)}（V3 耗时 < 50ms 视为没调模型）")


if __name__ == "__main__":
    asyncio.run(main())
