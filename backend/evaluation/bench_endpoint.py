"""端点并发测试：4 路同时生成，看是"真并行"还是"排队"

跑法（backend 目录下）：
    uv run python -m evaluation.bench_endpoint

做法：同一个提示词、max_tokens=300，先串行跑 4 次记总时长，再并发跑 4 次记总时长。
如果并发总时长 ≈ 单次时长，说明端点真并行（按天分段生成能快 ~4 倍）；
如果并发总时长 ≈ 串行总时长，说明在排队（按天分段只能省一点）。
"""
import asyncio
import os
import time

if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from app.utils.llm_factory import get_qwen_llm  # 和行程生成同一个网关/模型

PROMPT = "用约 200 字介绍杭州西湖一日游的路线，只输出正文，不要标题。"
N = 4  # 并发路数，对应"两波 1+2 / 3+4"


async def _one(llm, index: int) -> tuple[int, float, int]:
    started = time.perf_counter()
    result = await llm.ainvoke(PROMPT)
    return index, time.perf_counter() - started, len(str(result.content or ""))


async def main():
    llm = get_qwen_llm(streaming=False, temperature=0.7, max_tokens=300)

    started = time.perf_counter()
    seq = []
    for i in range(N):
        seq.append(await _one(llm, i))
    seq_total = time.perf_counter() - started

    started = time.perf_counter()
    par = await asyncio.gather(*[_one(llm, i) for i in range(N)])
    par_total = time.perf_counter() - started

    print(f"串行 {N} 次：总 {seq_total:.1f}s，单次 " + " / ".join(f"{t:.1f}s" for _, t, _ in seq))
    print(f"并发 {N} 次：总 {par_total:.1f}s，单次 " + " / ".join(f"{t:.1f}s" for _, t, _ in par))
    print(f"加速比：{seq_total / par_total:.2f}x（4.0x 表示完全并行，1.0x 表示完全排队）")
    print("输出字数：" + " / ".join(str(n) for _, _, n in par))


if __name__ == "__main__":
    asyncio.run(main())
