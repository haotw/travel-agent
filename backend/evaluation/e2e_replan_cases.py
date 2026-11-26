"""重选/回退的端到端用例（IP-003 的验收底座）

和 e2e_cases 的区别
------------------
- e2e_cases 测「生成行程」：seed 到行程步，让模型排每天的安排；
- 这里测「用户改需求后状态对不对」：seed 到已确认状态，发一句自然语言，
  检查回退、新条件、旧数据清理。

数据用什么
----------
- 模型：真实调用（测它对「改坐飞机」「酒店太贵」的理解）；
- MCP：假工具（固定候选）。这里测的是「条件写对没有」，不需要真实车次；
  真 MCP 每次价格不同，判断不了差异来自代码还是数据。

三条用例
--------
1. replan_transport_to_flight：住宿步说「改成航班」→ 交通条件覆盖、回退到交通、目的地保留
2. replan_back_to_transport：预算步说「重新选交通」→ 回退到交通、行程预算清空、上游保留
3. replan_hotel_cheaper：预算步说「酒店太贵」→ 回退到住宿、写价格上限、旧酒店清空、交通保留
"""
from __future__ import annotations

from evaluation.e2e_harness import D


def _booked_state(step: str) -> dict:
    """一份「交通、住宿、行程、预算都已确认」的状态"""
    return {
        "current_step": step,
        "selected_destination": "合肥、上海",
        "user_requirement": {
            "departure_city": "天津",
            "destination": "合肥、上海",
            "departure_date": D(10),
            "travel_days": 5,
            "adult_count": 2,
            "children_count": 0,
            "budget_min": 2000,
            "budget_max": 6000,
            "budget_level": "comfort",
            "travel_styles": ["culture"],
            "special_needs": None,
            "transport_types": ["train"],
            "food_preferences": ["specialty"],
            "accommodation_types": ["star_hotel"],
            "city_stays": [],
        },
        "auto_confirm": False,
        "selected_transport": "train",
        "selected_transport_legs": [
            "天津→合肥 G1 09:00-13:28 二等座300元",
            "合肥→上海 G3 09:00-10:30 二等座200元",
            "上海→天津 G2 18:30-23:00 二等座400元",
        ],
        "leg_selections": {
            "天津→合肥": "G1 09:00-13:28 二等座300元",
            "合肥→上海": "G3 09:00-10:30 二等座200元",
            "上海→天津": "G2 18:30-23:00 二等座400元",
        },
        "leg_prices": {"天津→合肥": 300.0, "合肥→上海": 200.0, "上海→天津": 400.0},
        "selected_accommodation_types": ["star_hotel"],
        "selected_hotels": [
            "合肥（x）：甲酒店，500元/晚",
            "上海（x）：乙酒店，800元/晚",
        ],
        "stay_prices": {"合肥": 500.0, "上海": 800.0},
        "itinerary": [{"day_number": 1}],
        "itinerary_body": [{"day": 1, "city": "合肥"}],
        "budget": {"transport": 900, "accommodation": 2600, "food": 1000,
                   "attractions": 500, "misc": 200, "total": 5200},
    }


REPLAN_CASES: list[dict] = [
    {
        "id": "replan_transport_to_flight",
        "note": "住宿步：改成航班",
        "user": "重新选交通，这次改成航班",
        "state": _booked_state("accommodation_planning"),
        # 期望：交通方式被覆盖，回退到交通步，目的地和需求保留
        "expect": {
            "current_step": "transport_planning",
            "transport_types": ["flight"],
            "keep": ["selected_destination", "user_requirement"],
            "cleared": ["selected_hotels", "itinerary_body", "budget"],
        },
    },
    {
        "id": "replan_back_to_transport",
        "note": "预算步：回到交通规划重新选",
        "user": "回到交通规划，重新选一下交通方式",
        "state": _booked_state("budget_summarization"),
        "expect": {
            "current_step": "transport_planning",
            "keep": ["selected_destination", "user_requirement"],
            "cleared": ["selected_hotels", "itinerary_body", "budget"],
        },
    },
    {
        "id": "replan_hotel_cheaper",
        "note": "预算步：酒店太贵，换便宜点",
        "user": "酒店太贵了，换便宜点",
        "state": _booked_state("budget_summarization"),
        # 期望：回退到住宿，写入更低的价格上限，旧酒店清空，交通和目的地保留
        "expect": {
            "current_step": "accommodation_planning",
            "keep": ["selected_destination", "selected_transport", "user_requirement"],
            "cleared": ["selected_hotels", "itinerary_body", "budget"],
            "accommodation_max_price_below": True,
        },
    },
    {
        "id": "replan_days_change",
        "note": "预算步：天数从 5 改成 4",
        "user": "改成 4 天吧",
        "state": _booked_state("budget_summarization"),
        # 期望：天数改了，日期变了对不上，车次/酒店/行程/预算作废，但交通方式保留
        "expect": {
            "current_step": "transport_planning",
            "travel_days": 4,
            "keep": ["selected_destination", "selected_transport", "user_requirement"],
            "cleared": ["selected_transport_legs", "selected_hotels", "itinerary_body", "budget"],
        },
    },
]
