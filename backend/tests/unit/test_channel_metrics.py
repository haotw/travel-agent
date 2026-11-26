"""指标聚合的纯函数测试（不连库）"""
from datetime import datetime, timedelta

from app.services.metrics_report import aggregate_channel_rows


def _rows():
    t0 = datetime(2026, 11, 26, 10, 0, 0)
    return [
        ("c1", "user", t0, {}),
        ("c1", "assistant", t0 + timedelta(seconds=4),
         {"channel": "direct", "inference_steps": "单查一趟车",
          "trace": [{"name": "route", "ms": 1200.0}, {"name": "tool:get-tickets", "ms": 5800.0}]}),
        ("c1", "user", t0 + timedelta(seconds=10), {}),
        ("c1", "assistant", t0 + timedelta(seconds=22),
         {"channel": "agent", "inference_steps": "路由判为规划：用户在确认目的地"}),
        ("c2", "user", t0, {}),
        ("c2", "assistant", t0 + timedelta(seconds=8),
         {"channel": "agent", "inference_steps": "路由判为规划：[降级] 路由模型不可用"}),
        ("c2", "assistant", t0 + timedelta(seconds=30), {"original": "旧回复，没有 channel"}),
    ]


def test_aggregate_counts_and_latency():
    report = aggregate_channel_rows(_rows(), days=7)
    assert report["turns"] == 3  # 三条带 channel 的助手回复
    assert report["unlabeled"] == 1  # 旧数据没有埋点
    assert report["routed"] == 2  # 两条走了模型路由
    assert report["deterministic"] == 1  # 直查那条
    assert report["channels"]["direct"]["turns"] == 1
    assert report["channels"]["direct"]["p50"] == 4.0  # 4 秒
    assert report["channels"]["agent"]["turns"] == 2
    assert report["channels"]["agent"]["fallback"] == 1
    assert report["channels"]["weather"]["turns"] == 0  # 没出现也列出来，方便看板对比
    assert report["fallback_rate"] == round(1 / 3, 4)
    assert report["nodes"]["route"] == {"count": 1, "avg_ms": 1200.0, "p95_ms": 1200.0}
    assert report["nodes"]["tool:get-tickets"]["avg_ms"] == 5800.0


def test_unknown_channel_goes_to_other():
    t0 = datetime(2026, 11, 26, 10, 0, 0)
    rows = [
        ("c1", "user", t0, {}),
        ("c1", "assistant", t0 + timedelta(seconds=2), {"channel": "something-new"}),
    ]
    report = aggregate_channel_rows(rows, days=7)
    assert report["channels"]["other"]["turns"] == 1
