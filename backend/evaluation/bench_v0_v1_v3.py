"""同一批通道用例上，三种做法的对照：V0 全走模型 / V1 只靠词表兜底 / V3 现状。

- V0：旧行为，每条都问一次模型（chat_route_safe），只输出"规划 / 闲聊"；
- V1：不调模型，只用词表兜底 fallback_router_result；
- V3：现状，plan_turn——确定性门禁先判，判不了的才问模型。

跑法（backend 目录下，要联网调学校模型，约 2 分钟）：
    .venv\\Scripts\\python.exe -m evaluation.bench_v0_v1_v3

结果同时写到 docs/eval-v0-v1-v3.md。
"""
import asyncio
import os
import statistics
import time

if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from loguru import logger  # 关掉路由自己的日志，只留结果表
logger.remove()

from app.agents.routers.chat_router import chat_route_safe, fallback_router_result  # noqa: E402
from app.services.turn_plan import plan_turn  # noqa: E402
from evaluation.midflow_cases import MIDFLOW_CASES  # noqa: E402
from evaluation.router_cases import CASES  # noqa: E402

ROWS = (
    [(c.msg, c.history or None, None, c.form, c.channel, c.note) for c in CASES if c.channel]
    + [(c.msg, c.history or None, c.state or None, None, c.channel, c.note)
       for c in MIDFLOW_CASES if c.channel]
)


def _as_channel(planning: bool) -> str:
    """旧路由只有一位布尔：规划→agent，其余→chat"""
    return "agent" if planning else "chat"


async def main() -> None:
    lines: list[str] = []

    # ---- V0：每条都问模型（旧方案没有表单概念，form 忽略） ----
    v0_rows = []
    for msg, hist, state, form, expect, note in ROWS:
        t0 = time.perf_counter()
        result = await chat_route_safe(msg, history=hist, state=state)
        v0_rows.append((_as_channel(result.is_itinerary_planning), time.perf_counter() - t0))

    # ---- V1：只靠词表兜底，不调模型 ----
    v1_rows = []
    for msg, hist, state, form, expect, note in ROWS:
        t0 = time.perf_counter()
        fb = fallback_router_result(msg, state=state, history=hist)
        v1_rows.append((_as_channel(fb.is_itinerary_planning), time.perf_counter() - t0))

    # ---- V3：现状；用计数包装器精确统计"到底调了几次模型"（超时也算调过） ----
    calls = 0

    async def counting_router(content, history=None, state=None):
        nonlocal calls
        calls += 1
        return await chat_route_safe(content, history=history, state=state)

    v3_rows = []
    for msg, hist, state, form, expect, note in ROWS:
        t0 = time.perf_counter()
        plan = await plan_turn(msg, history=hist, state=state, form=form, router=counting_router)
        v3_rows.append((plan.channel, time.perf_counter() - t0))

    n = len(ROWS)
    v0_hit = sum(1 for r, row in zip(v0_rows, ROWS) if r[0] == row[4])
    v1_hit = sum(1 for r, row in zip(v1_rows, ROWS) if r[0] == row[4])
    v3_hit = sum(1 for r, row in zip(v3_rows, ROWS) if r[0] == row[4])
    v0_t = [r[1] for r in v0_rows]
    v1_t = [r[1] for r in v1_rows]
    v3_t = [r[1] for r in v3_rows]

    lines.append("| 用例 | 期望 | V0 全走模型 | V1 纯词表 | V3 现状 | V0 耗时 | V3 耗时 |")
    lines.append("|---|---|---|---|---|---|---|")
    for (msg, _h, _s, _f, expect, _note), r0, r1, r3 in zip(ROWS, v0_rows, v1_rows, v3_rows):
        lines.append(f"| {msg[:16]} | {expect} | {r0[0]} | {r1[0]} | {r3[0]} | {r0[1]:.2f}s | {r3[1]:.2f}s |")

    lines.append("")
    lines.append(f"用例 {n} 条")
    lines.append(f"- V0 全走模型：命中 {v0_hit}/{n}，均值 {statistics.mean(v0_t):.2f}s，"
                 f"最大 {max(v0_t):.2f}s，模型调用 {n} 次")
    lines.append(f"- V1 纯词表兜底：命中 {v1_hit}/{n}，均值 {statistics.mean(v1_t) * 1000:.2f}ms，模型调用 0 次")
    lines.append(f"- V3 现状：命中 {v3_hit}/{n}，均值 {statistics.mean(v3_t):.2f}s，"
                 f"最大 {max(v3_t):.2f}s，模型调用 {calls} 次"
                 f"（跳过 {n - calls} 条，占 {(n - calls) / n:.0%}）")
    lines.append(f"- V3 相对 V0：均值 {statistics.mean(v0_t):.2f}s → {statistics.mean(v3_t):.2f}s，"
                 f"降 {(1 - statistics.mean(v3_t) / statistics.mean(v0_t)):.0%}"
                 if statistics.mean(v0_t) else "")

    out = "\n".join(lines)
    print(out, flush=True)
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "docs", "eval-v0-v1-v3.md"), "w", encoding="utf-8") as f:
        f.write("# V0 / V1 / V3 通道对照\n\n" + out + "\n")


if __name__ == "__main__":
    asyncio.run(main())
