"""节点级 trace：记耗时、出摘要（不依赖业务）"""
import time

from app.core.turn_trace import TurnTrace


def test_span_records_milliseconds():
    trace = TurnTrace()
    with trace.span("route"):
        time.sleep(0.003)
    spans = trace.as_list()
    assert len(spans) == 1
    assert spans[0]["name"] == "route"
    assert spans[0]["ms"] >= 2  # 至少几毫秒


def test_summary_puts_slowest_first():
    trace = TurnTrace()
    trace.record("fast", 10)
    trace.record("slow", 5000)
    assert trace.summary().startswith("slow=5000.0ms")
