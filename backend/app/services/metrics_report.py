"""通道指标聚合：从消息表还原"每一轮走了哪条通道、花了多久"

不新建表：每一轮回复的 extra_info 里已经有 channel/inference_steps，
用户消息和助手消息的 created_at 之差就是这一轮的端到端耗时。
（Prometheus 那边另有实时直方图；这里给"按天回看"用。）
"""
from collections import defaultdict  # 按通道聚
from datetime import datetime, timedelta  # 时间窗口
import math  # 百分位取整
from typing import Any, Iterable, Optional  # 类型提示

from sqlalchemy import select  # 拼查询
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话

from app.models.conversation import Conversation  # 按用户过滤会话
from app.models.message import Message  # 消息表

KNOWN_CHANNELS = ("direct", "weather", "lookup", "express", "agent", "chat")  # 固定通道名


def _percentile(values: list[float], p: float) -> Optional[float]:  # 最近秩法算百分位
    """p=0.95 就是 95 分位；空列表返回 None"""
    if not values:  # 没有数据
        return None
    ordered = sorted(values)  # 从小到大
    index = max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))  # 最近秩
    return round(ordered[index], 2)  # 秒，保留两位


def aggregate_channel_rows(  # 纯函数：给测试用，不碰数据库
    rows: Iterable[tuple[Any, str, datetime, dict | None]], days: int = 7,
) -> dict:
    """把消息行聚合成通道报告

    rows：每条是 (conversation_id, role, created_at, extra_info)，按会话、时间升序
    """
    buckets: dict[str, dict] = defaultdict(lambda: {"turns": 0, "latencies": [], "fallback": 0})  # 每通道
    node_values: dict[str, list[float]] = defaultdict(list)  # 节点级耗时：节点名 → 毫秒列表
    last_user: dict[Any, datetime] = {}  # 每个会话最近一条用户消息的时间
    unlabeled = 0  # 没有 channel 的助手消息（旧数据）
    routed = 0  # 走了模型路由的轮次
    for conv, role, created_at, extra in rows:  # 一条条看
        extra = extra or {}  # 可能是 None
        if role == "user":  # 用户消息：记开始时间
            last_user[conv] = created_at
            continue
        if role != "assistant":  # 只统计助手回复
            continue
        channel = extra.get("channel")  # 这一轮走的通道
        if not channel:  # 旧数据没有埋点
            unlabeled += 1
            continue
        if channel not in KNOWN_CHANNELS:  # 未知通道归到 other，防止标签爆炸
            channel = "other"
        bucket = buckets[channel]  # 这个通道的桶
        bucket["turns"] += 1  # 轮次 +1
        start = last_user.pop(conv, None)  # 这一轮的开始时间
        if start is not None:  # 配上了用户消息
            bucket["latencies"].append(max(0.0, (created_at - start).total_seconds()))
        steps = str(extra.get("inference_steps") or "")  # 分流依据
        if steps.startswith("路由判为"):  # 走了模型路由
            routed += 1
        if "[降级]" in steps:  # 路由失败降级
            bucket["fallback"] += 1
        for span in extra.get("trace") or []:  # 节点级耗时
            if isinstance(span, dict) and span.get("name") and isinstance(span.get("ms"), (int, float)):  # 结构正常
                node_values[str(span["name"])].append(float(span["ms"]))  # 记到对应节点

    channels: dict[str, dict] = {}  # 输出
    for name in KNOWN_CHANNELS + ("other",):  # 按固定顺序
        if name not in buckets:  # 没出现的通道也列出来（0），看板好对比
            channels[name] = {"turns": 0, "p50": None, "p95": None, "max": None, "fallback": 0}
            continue
        bucket = buckets[name]  # 这个通道
        latencies = bucket["latencies"]  # 耗时列表
        channels[name] = {
            "turns": bucket["turns"],  # 轮次
            "p50": _percentile(latencies, 0.50),  # 中位
            "p95": _percentile(latencies, 0.95),  # 95 分位
            "max": round(max(latencies), 2) if latencies else None,  # 最大
            "fallback": bucket["fallback"],  # 路由降级次数
        }
    total = sum(item["turns"] for item in channels.values())  # 总轮次
    nodes = {  # 节点级汇总：按最大耗时排，先看最慢的
        name: {
            "count": len(values),  # 出现次数
            "avg_ms": round(sum(values) / len(values), 1),  # 平均毫秒
            "p95_ms": _percentile(values, 0.95),  # 95 分位毫秒
        }
        for name, values in sorted(node_values.items(), key=lambda kv: -max(kv[1]))
    }
    return {
        "days": days,  # 窗口
        "turns": total,  # 总轮次
        "unlabeled": unlabeled,  # 没有 channel 埋点的旧回复
        "routed": routed,  # 走了模型路由的轮次
        "deterministic": max(0, total - routed),  # 确定性规则直接定的轮次（含门禁/V3/表单等）
        "fallback_rate": round(sum(item["fallback"] for item in channels.values()) / total, 4) if total else 0.0,
        "channels": channels,  # 分通道明细
        "nodes": nodes,  # 节点级耗时（路由/通道/模型/工具/清单）
    }


async def channel_report(  # 查询 + 聚合
    db: AsyncSession, user_id: Any = None, days: int = 7,
) -> dict:
    """最近 N 天的通道报告；user_id 为空表示全部用户"""
    since = datetime.now() - timedelta(days=max(1, int(days)))  # 时间窗口
    query = select(  # 只取聚合需要的列
        Message.conversation_id, Message.role, Message.created_at, Message.extra_info,
    ).where(Message.created_at >= since).order_by(Message.conversation_id, Message.created_at)  # 按会话、时间排
    if user_id is not None:  # 只看某个用户
        query = query.join(Conversation, Conversation.id == Message.conversation_id).where(
            Conversation.user_id == user_id)  # 加用户条件
    rows = (await db.execute(query)).all()  # 取出来
    report = aggregate_channel_rows(rows, days=days)  # 聚合
    report["scope"] = "me" if user_id is not None else "all"  # 口径
    return report
