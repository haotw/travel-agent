"""端到端生成评测的运行环境：真模型 + 假 MCP + 内存 checkpointer/store

和 tests/offline/run_offline.py 的区别
------------------------------------
- run_offline 用 ScriptedLLM（假模型）：测的是「代码在固定模型输出下的行为」，
  快、可重复，但测不出「模型按真实提示词生成得好不好」；
- 这里用真模型（千问），测的是「提示词 + 中间件 + 工具校验 + 渲染」整条链路
  在真实模型下的产出质量。

外部数据仍然要固定：车票、航班、天气都走假 MCP（样本格式和 run_offline 一致）。
否则今天查到 G1、明天查到 G2，分数差异说不清是代码变了还是数据变了。

成本与稳定性
------------
每条用例跑一次完整行程生成（约 5~15 次模型调用），再跑 3 次裁判打分。
模型有随机性，所以：裁判 temperature=0（见 llm_factory），评分看多次中位数，
单次结果只当参考。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

# 项目根加入 sys.path，evaluation/ 下的模块才 import 得到 app
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.store.memory import InMemoryStore  # noqa: E402

TODAY = date.today()  # 评测运行的当天
D = lambda n: (TODAY + timedelta(days=n)).isoformat()  # noqa: E731

# 假工具收到的入参，排查时看（和 run_offline 的 CALLS 同义）
CALLS: list = []


# ============== 假 MCP 工具（样本格式和 tests/offline/run_offline.py 一致） ==============
def _train_text(frm: str, to: str) -> str:
    """假 12306 返回：三趟车，格式照着真实样本写"""
    out = []
    for code, dep, arr, dur, price in (
        ("G1", "09:00", "13:28", "04:28", 553),
        ("G3", "07:00", "12:30", "05:30", 520),
        ("G5", "14:00", "18:20", "04:20", 600),
    ):
        out.append(
            f"{code} {frm}南(telecode:AAA) -> {to}虹桥(telecode:BBB) {dep} -> {arr} 历时：{dur}\n"
            f"- 一等座: 有票 {price * 1.7:.1f}元\n- 二等座: 有票 {price:.1f}元"
        )
    return "\n".join(out)


async def get_tickets(**kw):
    CALLS.append(("get-tickets", dict(kw)))
    return _train_text(kw.get("fromStation", ""), kw.get("toStation", ""))


async def search_flights(**kw):
    CALLS.append(("searchFlightsByDepArr", dict(kw)))
    data = [
        {
            "FlightNo": f"CA{1500 + i}",
            "FlightDeptimePlanDate": f"{kw.get('date')} {8 + i % 12:02d}:00:00",
            "FlightArrtimePlanDate": f"{kw.get('date')} {10 + i % 12:02d}:10:00",
            "FlightCompany": "中国国际航空股份有限公司",
            "FlightDepAirport": "北京首都",
            "FlightArrAirport": "上海虹桥",
            "OntimeRate": "90%",
            "ShareFlag": "0",
        }
        for i in range(2)
    ]
    return "Flight search results: " + repr({"code": 200, "message": "Success", "data": data})


async def flight_price(**kw):
    CALLS.append(("getFlightPriceByCities", dict(kw)))
    data = [
        {"flightno": f"CA{1500 + i}", "cabins": [
            {"cabinclass": "C", "price": 3000},
            {"cabinclass": "Y", "price": 900 + i * 10},
        ]}
        for i in range(2)
    ]
    return "Flight prices: " + repr({"code": 200, "message": "Success", "data": data})


async def driving(**kw):
    CALLS.append(("maps_direction_driving", dict(kw)))
    return json.dumps(
        {
            "origin": kw.get("origin"),
            "destination": kw.get("destination"),
            "paths": [{
                "path": "", "distance": "1213000", "duration": "43200",
                "steps": [{"instruction": "沿京沪高速行驶"}],
            }],
        },
        ensure_ascii=False,
    )


async def weather(**kw):
    CALLS.append(("get_weather_forecast", dict(kw)))
    casts = [
        {
            "date": D(i), "dayweather": "晴", "nightweather": "多云",
            "daytemp": str(18 - i), "nighttemp": str(8 - i),
            "daywind": "北", "daypower": "3",
        }
        for i in range(4)
    ]
    return json.dumps({"city": kw.get("city"), "casts": casts}, ensure_ascii=False)


def _tool(fn, name: str, props: list[str], required: list[str]) -> StructuredTool:
    return StructuredTool(
        name=name, description=name, coroutine=fn,
        args_schema={
            "type": "object",
            "properties": {k: {"type": "string"} for k in props},
            "required": required,
        },
    )


TOOLS = [
    _tool(get_tickets, "get-tickets", ["date", "fromStation", "toStation"],
          ["date", "fromStation", "toStation"]),
    _tool(search_flights, "searchFlightsByDepArr", ["date", "dep", "arr"], ["date", "dep", "arr"]),
    _tool(flight_price, "getFlightPriceByCities", ["dep_city", "arr_city", "dep_date"],
          ["dep_city", "arr_city", "dep_date"]),
    _tool(driving, "maps_direction_driving", ["origin", "destination"], ["origin", "destination"]),
    _tool(weather, "get_weather_forecast", ["city"], ["city"]),
]


class FakeMCP:
    """假的 MCP 客户端：返回固定工具表，不联网"""

    async def get_tools(self):
        return TOOLS


SAVER = InMemorySaver()  # 内存 checkpoint：每个会话的状态存这里
STORE = InMemoryStore()  # 内存长期记忆：评测不需要真实偏好


class _Mem:
    """空的长期记忆服务：不给提示词塞历史偏好，保证每条用例起点一致"""

    async def format_memory_for_prompt(self, uid: str) -> str:
        return ""


_PATCHED = False


def _quiet_logs() -> None:
    """关掉日志：Windows 控制台是 GBK，日志里的 emoji 会刷一屏 UnicodeEncodeError"""
    if os.environ.get("E2E_VERBOSE") == "1":
        return
    from loguru import logger
    logger.remove()


def patch_offline() -> None:
    """把外部依赖换成假的；模型保持真实（不 patch LLM）

    注意和 run_offline.patch() 的区别：这里**不**替换 get_llm，
    所以整轮规划用的是真实千问，能测出生成质量。
    """
    global _PATCHED
    if _PATCHED:
        return
    import app.tools.mcp_tools as mt
    import app.agents.handoffs.travel_agent as ta
    import app.core.middleware as mw
    import app.services.itinerary_render as ir

    async def _mcp(*a, **k):
        return FakeMCP()

    async def _cp():
        return SAVER

    async def _st():
        return STORE

    async def _mem():
        return _Mem()

    mt.get_mcp_client = _mcp
    ta.get_checkpointer = _cp
    ta.get_store = _st
    mw.get_user_memory_service = _mem
    ir._RENDER_CPS = 0  # 评测不控速：正文一次发完，不然每条都要等"打字"
    _quiet_logs()  # 放在所有 app 模块 import 之后：app.utils.logger 会把 sink 加回来
    _PATCHED = True


def fresh_thread(name: str) -> str:
    """每次评测一个新会话 id，避免上一次的 checkpoint 串到下一次"""
    return f"e2e-{name}-{uuid.uuid4().hex[:8]}"


async def seed(conv: str, values: dict) -> None:
    """把状态预置到某一步，模拟"用户已经选好交通住宿、正等行程"的场景"""
    from app.agents.handoffs.travel_agent import create_travel_agent

    agent = await create_travel_agent()
    cfg = {"configurable": {"thread_id": conv}}
    await agent.aupdate_state(
        cfg,
        {
            "messages": [
                HumanMessage(content="（历史）"),
                AIMessage(content="（历史回复）"),
            ],
            **values,
        },
        as_node="model",
    )


async def run_case(case: dict, timeout: float = 600.0) -> dict:
    """跑一条端到端用例：seed → 真模型生成 → 返回正文和状态

    timeout：单条最长等多久。真模型生成长 JSON、被校验退回后重写时可能很慢，
    加个上限，免得一条卡住把整个评测拖死。
    """
    patch_offline()
    from app.core.event_stream import EventStream
    from app.services.chat_stream_executor import execute_turn

    conv = fresh_thread(case["id"])
    await seed(conv, case["state"])

    stream = EventStream()
    started = time.perf_counter()
    error = ""
    text, step, ready, body = "", None, False, None
    try:
        text, step, ready, body = await asyncio.wait_for(
            execute_turn("e2e-user", conv, case["user"], True, stream),
            timeout=timeout,
        )
    except asyncio.TimeoutError:  # 超时也记成一条失败，不让整批评测卡住
        error = f"TimeoutError: 超过 {timeout:.0f} 秒未完成"
    except Exception as exc:  # 单条失败不影响其它用例，记下来
        error = f"{type(exc).__name__}: {exc}"
    seconds = time.perf_counter() - started

    # 跑完读一次最终状态，硬校验要用
    from app.agents.handoffs.travel_agent import create_travel_agent

    snap = await (await create_travel_agent()).aget_state({"configurable": {"thread_id": conv}})
    values = dict(snap.values or {})

    return {
        "id": case["id"],
        "note": case["note"],
        "error": error,
        "seconds": round(seconds, 1),
        "text": text,
        "step": step,
        "itinerary_ready": ready,
        "body": body,
        "state": {
            "user_requirement": values.get("user_requirement") or {},
            "itinerary_body": values.get("itinerary_body") or [],
            "budget": values.get("budget") or {},
            "selected_transport_legs": values.get("selected_transport_legs") or [],
        },
    }
