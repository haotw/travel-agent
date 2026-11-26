"""一轮对话的节点级耗时

以前只有"这一轮一共多久"（channel 指标），慢的时候还得翻日志猜卡在哪。
这里把路由、通道、模型调用、每个工具调用各记一段，随消息存进 extra_info.trace，
排查和看板都能直接看"哪一步最慢"。

只记毫秒数，不记参数和返回内容（隐私/体积）。
"""
import time  # perf_counter：单调时钟
from contextlib import contextmanager  # 上下文管理器：with trace.span("x")
from typing import Iterator  # 类型提示


class TurnTrace:
    """一轮对话的计时器；失败也不影响业务，只是少几条记录"""

    def __init__(self) -> None:
        self._spans: list[dict] = []  # [{"name": "...", "ms": 12.3}]

    def record(self, name: str, ms: float) -> None:
        """记一段耗时（毫秒）"""
        self._spans.append({"name": name, "ms": round(float(ms), 1)})

    @contextmanager
    def span(self, name: str) -> Iterator[None]:
        """with 包住的代码记成一个节点；抛异常也照记（便于看失败卡在哪）"""
        started = time.perf_counter()  # 开始
        try:
            yield  # 跑业务
        finally:
            self.record(name, (time.perf_counter() - started) * 1000)  # 结束记一笔

    def as_list(self) -> list[dict]:
        """给 extra_info 用"""
        return list(self._spans)

    def summary(self) -> str:
        """一行摘要：最慢的几个节点，日志里一眼看"""
        top = sorted(self._spans, key=lambda item: item["ms"], reverse=True)[:8]  # 最慢的前 8 个
        return " ".join(f"{item['name']}={item['ms']}ms" for item in top) or "（无）"
