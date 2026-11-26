"""L2：通道回归集（不调模型）

给定「用户这句话 + 会话状态 + 路由结果」，验证走的是哪条通道。
凡是需要模型判断的地方都注入桩函数，一条网络请求都不发——这样改分流代码能秒级回归。

这里只验"谁接这一轮"，不验"接住之后干得好不好"。
"""
import asyncio

import pytest

from app.agents.routers.chat_router import RouterResult, fallback_router_result
from app.services.turn_plan import TurnPlan, plan_turn


def _router(planning: bool):
    """造一个固定结论的路由桩：不联网，直接返回 planning"""

    async def _stub(content, history=None, state=None):
        return RouterResult(
            is_itinerary_planning=planning,
            inference_log="[stub] 测试桩",
            skills=[],
        )

    return _stub


async def _forbidden_router(*args, **kwargs):
    raise AssertionError("这条消息不该调用模型路由")


def _plan(content, **kwargs):
    """同步跑一次分流（测试里不用 asyncio 插件）"""
    return asyncio.run(plan_turn(content, **kwargs))


# ===== 确定性门禁：天气/直查不该经过模型 =====
def test_weather_question_skips_router():
    p = _plan("明天杭州天气怎么样", router=_forbidden_router)
    assert p.channel == "weather"
    assert "天气" in p.reason


def test_weather_smalltalk_is_not_weather_channel():
    # "今天天气不错啊"是闲聊，不能拿去查天气（P0-3 的边界）
    p = _plan("今天天气不错啊", router=_router(planning=False))
    assert p.channel == "chat"


def test_weather_smalltalk_with_question_mark_still_chat():
    p = _plan("今天天气不错吧？", router=_router(planning=False))
    assert p.channel == "chat"


def test_planning_request_with_weather_word_stays_agent():
    # "帮我规划杭州三天，顺便看看天气"是要行程，不能被天气通道抢走
    p = _plan("帮我规划杭州三天，顺便看看天气", router=_router(planning=True))
    assert p.channel == "agent"


def test_train_ticket_query_skips_router():
    p = _plan("查明天上海到杭州的高铁票", router=_forbidden_router)
    assert p.channel == "direct"


def test_pending_ticket_query_skips_router():
    # 上一轮直查追问过出发地，这轮用户只回"杭州"，也要回到直查
    p = _plan("杭州", has_pending=True, router=_forbidden_router)
    assert p.channel == "direct"


# ===== 表单 / 续跑：不用判 =====
def test_form_with_auto_confirm_is_express():
    p = _plan("随便", form={"auto_confirm": True}, router=_forbidden_router)
    assert p.channel == "express"


def test_form_without_auto_confirm_is_agent():
    p = _plan("随便", form={"auto_confirm": False}, router=_forbidden_router)
    assert p.channel == "agent"


def test_force_planning_skips_router():
    p = _plan("我已按卡片选定全部车次", force_planning=True, router=_forbidden_router)
    assert p.channel == "agent"


# ===== 普通消息：交给模型路由 =====
def test_router_planning_true_is_agent():
    p = _plan("帮我规划去杭州的行程", router=_router(planning=True))
    assert p.channel == "agent"


def test_router_planning_false_is_chat():
    p = _plan("你好呀", router=_router(planning=False))
    assert p.channel == "chat"


# ===== V3：寒暄、中途短回答不再问模型 =====
def test_smalltalk_skips_router():
    p = _plan("你好呀", router=_forbidden_router)
    assert p.channel == "chat"


def test_thanks_skips_router():
    p = _plan("谢谢你", router=_forbidden_router)
    assert p.channel == "chat"


def test_midflow_short_answer_skips_router():
    # 已经在交通步，用户只回"高铁吧"：状态机上下文已经说明是延续
    p = _plan("高铁吧", state={"current_step": "transport_planning"}, router=_forbidden_router)
    assert p.channel == "agent"


def test_midflow_confirm_skips_router():
    p = _plan("好的", state={"current_step": "accommodation_planning"}, router=_forbidden_router)
    assert p.channel == "agent"


def test_midflow_long_question_still_uses_router():
    # 长句可能是在问计划是否合理，不能一刀切当延续
    p = _plan("帮我看看这个行程安排合理吗", state={"current_step": "itinerary_generation"}, router=_router(True))
    assert p.channel == "agent"


def test_requirement_step_short_answer_still_uses_router():
    # 需求收集最前面还没有上下文，"杭州"是答目的地，仍要问模型
    p = _plan("杭州", state={"current_step": "requirement_collection"}, router=_router(True))
    assert p.channel == "agent"


# ===== 路由降级（P0-1）=====
def test_fallback_prefers_planning_for_trip_words():
    assert fallback_router_result("帮我规划杭州三日游", {}).is_itinerary_planning is True


def test_fallback_chat_for_greeting():
    assert fallback_router_result("你好呀", {}).is_itinerary_planning is False


def test_fallback_treats_mid_flow_as_continuation():
    state = {"current_step": "transport_planning"}
    assert fallback_router_result("高铁吧", state).is_itinerary_planning is True


def test_fallback_uses_history_when_assistant_asked():
    # 降级时用户只回"杭州"，上一条助手在问目的地——这是规划的延续，不能判闲聊
    history = ["assistant: 请问您想去哪里旅游？"]
    assert fallback_router_result("杭州", {}, history).is_itinerary_planning is True


def test_fallback_detects_editing_a_specific_day():
    assert fallback_router_result("把第三天换成西湖").is_itinerary_planning is True


def test_fallback_still_chat_for_greeting_with_history():
    history = ["assistant: 你好呀，我是您的旅行助手"]
    assert fallback_router_result("哈哈你真有意思", {}, history).is_itinerary_planning is False


def test_fallback_is_used_when_router_raises(monkeypatch):
    # 路由抛异常时，chat_route_safe 不该把异常抛给整轮对话
    from app.agents.routers import chat_router as module

    async def _boom(*args, **kwargs):
        raise RuntimeError("端点挂了")

    monkeypatch.setattr(module, "chat_route", _boom)
    result = asyncio.run(module.chat_route_safe("帮我规划杭州三日游"))
    assert result.is_itinerary_planning is True
    assert "降级" in result.inference_log
