"""L1：路由降级的 mock 用例（不联网、不等真实超时）

做法：把超时阈值压到 50ms，用一个"永远不返回 / 立刻报错 / 正常返回"的假 chat_route 替掉真调用，
整条链路（熔断 → 闸门 → wait_for → fallback）都是真代码，只是把时钟压缩了。
所以"端点卡死"这种线上要等 3 秒、还未必复现的情况，这里 50 毫秒就能稳定跑一遍。
"""
import asyncio
import time

import pytest

from app.agents.routers import chat_router
from app.agents.routers.chat_router import RouterResult
from app.services.turn_plan import plan_turn


@pytest.fixture(autouse=True)
def _reset_breaker():
    """熔断是进程内状态，用例之间必须清干净，否则互相污染"""
    chat_router._BREAKER.update(state="closed", fail_streak=0, open_until=0.0, probe=False)
    chat_router._GATES.clear()
    yield
    chat_router._BREAKER.update(state="closed", fail_streak=0, open_until=0.0, probe=False)
    chat_router._GATES.clear()


def _run(coro):
    return asyncio.run(coro)


def _hang():
    async def hang(*a, **k):
        await asyncio.sleep(5)  # 比超时阈值大得多，必然触发超时；测试结束时任务被取消
    return hang


def test_timeout_degrades_fast(monkeypatch):
    """端点卡死：必须在超时后立刻按词表降级，而不是把整轮拖住"""
    monkeypatch.setattr(chat_router, "ROUTER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(chat_router, "chat_route", _hang())

    t0 = time.perf_counter()
    r = _run(chat_router.chat_route_safe("帮我规划杭州三天"))
    assert time.perf_counter() - t0 < 0.5
    assert r.is_itinerary_planning is True      # 降级按词表判：有"规划"→ 当规划
    assert "降级" in r.inference_log


def test_plan_turn_still_routes_when_router_dead(monkeypatch):
    """整轮分流不能因为路由挂了而失败：用户照样拿到回复"""
    monkeypatch.setattr(chat_router, "ROUTER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(chat_router, "chat_route", _hang())

    plan = _run(plan_turn("帮我规划杭州三天", router=chat_router.chat_route_safe))
    assert plan.channel == "agent"
    assert "降级" in plan.reason


def test_gate_full_degrades_immediately(monkeypatch):
    """闸门满了：抢不到名额就按规则降级，不排队"""
    monkeypatch.setattr(chat_router.settings, "router_gate", 2)
    calls = 0

    async def ok(*a, **k):
        nonlocal calls
        calls += 1
        return RouterResult(is_itinerary_planning=True, inference_log="不该被调用", skills=[])

    monkeypatch.setattr(chat_router, "chat_route", ok)

    async def main():
        sem = chat_router._gate()
        await sem.acquire()
        await sem.acquire()          # 两个名额都占满
        t0 = time.perf_counter()
        r = await chat_router.chat_route_safe("帮我规划杭州三天")
        return r, time.perf_counter() - t0

    r, elapsed = _run(main())
    assert calls == 0                    # 根本没打端点
    assert r.is_itinerary_planning is True
    assert elapsed >= 0.15              # 等了 0.2 秒才放弃
    assert elapsed < 1.0


def test_concurrency_is_bounded(monkeypatch):
    """50 并发同时卡住：同时在飞的请求不超过闸门，全部降级、没有异常"""
    monkeypatch.setattr(chat_router, "ROUTER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(chat_router.settings, "router_fails_to_open", 10 ** 6)  # 关掉熔断，单测闸门
    live = 0
    peak = 0

    async def hang(*a, **k):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        try:
            await asyncio.sleep(5)
        finally:
            live -= 1

    monkeypatch.setattr(chat_router, "chat_route", hang)

    async def main():
        t0 = time.perf_counter()
        plans = await asyncio.gather(*[
            plan_turn(f"帮我规划杭州{i}天", router=chat_router.chat_route_safe) for i in range(50)
        ])
        return plans, time.perf_counter() - t0

    plans, elapsed = _run(main())
    assert len(plans) == 50
    assert all(p.channel == "agent" for p in plans)
    assert peak <= 8                     # 闸门默认 8
    assert elapsed < 3.0


def test_circuit_opens_after_failures(monkeypatch):
    """连续 3 次失败后熔断打开：第 4 次不打端点，直接降级"""
    calls = 0

    async def boom(*a, **k):
        nonlocal calls
        calls += 1
        raise RuntimeError("endpoint down")

    monkeypatch.setattr(chat_router, "chat_route", boom)

    for _ in range(3):
        _run(chat_router.chat_route_safe("你好呀"))
    assert calls == 3
    assert chat_router._BREAKER["state"] == "open"

    t0 = time.perf_counter()
    r = _run(chat_router.chat_route_safe("你好呀"))
    assert calls == 3                    # 没再打端点
    assert time.perf_counter() - t0 < 0.05
    assert r.is_itinerary_planning is False


def test_half_open_allows_only_one_probe():
    """到期后只放一个探针，第二个请求仍然直接降级"""
    chat_router._BREAKER.update(state="open", fail_streak=3, open_until=0.0, probe=False)
    assert chat_router._breaker_allow() is True     # 第一个成为探针
    assert chat_router._breaker_allow() is False    # 后面的一律降级
    chat_router._breaker_release_probe()            # 探针没打成（比如被闸门挡了）
    assert chat_router._breaker_allow() is True     # 名额让回去，下一个可以试


def test_probe_success_closes_circuit(monkeypatch):
    """探针成功 → 熔断关闭，恢复正常调用"""
    calls = 0

    async def ok(*a, **k):
        nonlocal calls
        calls += 1
        return RouterResult(is_itinerary_planning=True, inference_log="探针成功", skills=[])

    monkeypatch.setattr(chat_router, "chat_route", ok)
    chat_router._BREAKER.update(state="open", fail_streak=3, open_until=0.0, probe=False)

    r = _run(chat_router.chat_route_safe("帮我规划杭州三天"))
    assert calls == 1 and r.is_itinerary_planning is True
    assert chat_router._BREAKER["state"] == "closed"

    _run(chat_router.chat_route_safe("帮我规划杭州三天"))   # 关闭后照常打端点
    assert calls == 2
