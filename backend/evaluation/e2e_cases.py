"""端到端生成评测的场景集

每条用例：预置状态（交通、住宿已确认，正等生成行程）+ 用户这一句话 + 期望。

为什么从「行程生成」这一步开始，而不是从需求收集开始
--------------------------------------------------
从需求收集开始要模拟多轮对话和卡片提交，任何一轮模型跑偏都会让后面全跑不成，
测出来的是「模型会不会聊天」，不是「行程生成得好不好」。预置到行程步，能稳定
覆盖真正决定质量的链路：提示词 → 中间件强推提交 → 工具硬校验 → 渲染 → 预算。

场景矩阵（覆盖不同天数、预算、人数、风格）
----------------------------------------
- single_city_3d   单城 3 天，最常见入口，基线
- multi_city_4d    两城 4 天，考验城市覆盖和天数分配
- tight_budget_2d  预算紧（人均 1500），考验档次匹配
- with_children_3d 带儿童，考验节奏和亲子友好
- long_stay_5d     5 天单城，考验完整性不注水
"""
from __future__ import annotations

from evaluation.e2e_harness import D


def _state(
    dep: str,
    dest: str,
    days: int,
    adults: int,
    children: int,
    budget_min: float,
    budget_max: float,
    style: str,
    hotel: str,
    food: str,
    hotel_price: float,
    leg_price: float,
) -> dict:
    """构造一份「交通、住宿、餐饮都已确认」的状态，直接停在行程步"""
    out_leg = f"{dep}→{dest} G1 09:00-13:28 二等座{leg_price:.0f}元"
    # 返程放晚上（18:30 开），第 3 天白天才能安排活动；下午的返程会让下午和晚上都变成
    # "在路上"，模型写的活动会被 submit_itinerary_body_tool 反复退回
    back_leg = f"{dest}→{dep} G2 18:30-23:00 二等座{leg_price:.0f}元"
    return {
        "current_step": "itinerary_generation",
        "selected_destination": dest,
        "user_requirement": {
            "departure_city": dep,
            "destination": dest,
            "departure_date": D(10),
            "travel_days": days,
            "adult_count": adults,
            "children_count": children,
            "budget_min": budget_min,
            "budget_max": budget_max,
            "budget_level": "comfort",
            "travel_styles": [style],
            "special_needs": None,
            "transport_types": ["train"],
            "food_preferences": [food],
            "accommodation_types": [hotel],
            "city_stays": [],
        },
        "auto_confirm": True,
        "selected_transport": "train",
        "selected_accommodation_types": [hotel],
        "selected_food_types": [food],
        "selected_transport_legs": [out_leg, back_leg],
        "leg_selections": {
            f"{dep}→{dest}": f"G1 09:00-13:28 二等座{leg_price:.0f}元",
            f"{dest}→{dep}": f"G2 18:30-23:00 二等座{leg_price:.0f}元",
        },
        "leg_prices": {f"{dep}→{dest}": leg_price, f"{dest}→{dep}": leg_price},
        "selected_hotels": [f"{dest}（x）：如家，{hotel_price:.0f}元/晚"],
        "stay_prices": {dest: hotel_price},
    }


def _multi_state(dep: str, cities: list[str], days: int, adults: int,
                 budget_min: float, budget_max: float) -> dict:
    """两城场景：三段交通（去程、城际、返程），每城住一半天数"""
    a, b = cities
    legs = [
        f"{dep}→{a} G1 09:00-13:28 二等座553元",
        f"{a}→{b} G3 09:00-10:30 二等座50元",
        f"{b}→{dep} G2 18:30-23:00 二等座520元",
    ]
    return {
        "current_step": "itinerary_generation",
        "selected_destination": "、".join(cities),
        "user_requirement": {
            "departure_city": dep,
            "destination": "、".join(cities),
            "departure_date": D(10),
            "travel_days": days,
            "adult_count": adults,
            "children_count": 0,
            "budget_min": budget_min,
            "budget_max": budget_max,
            "budget_level": "comfort",
            "travel_styles": ["culture", "food"],
            "special_needs": None,
            "transport_types": ["train"],
            "food_preferences": ["specialty"],
            "accommodation_types": ["comfort_hotel"],
            "city_stays": [],
        },
        "auto_confirm": True,
        "selected_transport": "train",
        "selected_accommodation_types": ["comfort_hotel"],
        "selected_food_types": ["specialty"],
        "selected_transport_legs": legs,
        "leg_selections": {
            f"{dep}→{a}": "G1 09:00-13:28 二等座553元",
            f"{a}→{b}": "G3 09:00-10:30 二等座50元",
            f"{b}→{dep}": "G2 18:30-23:00 二等座520元",
        },
        "leg_prices": {f"{dep}→{a}": 553.0, f"{a}→{b}": 50.0, f"{b}→{dep}": 520.0},
        "selected_hotels": [
            f"{a}（x）：全季，450元/晚",
            f"{b}（x）：全季，380元/晚",
        ],
        "stay_prices": {a: 450.0, b: 380.0},
    }


E2E_CASES: list[dict] = [
    {
        "id": "single_city_3d",
        "note": "单城 3 天 · 2 人 · 经济型 · 文化",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "上海", 3, 2, 0, 2000, 6000, "culture",
                        "economy_hotel", "specialty", 300, 553),
        "expect": {"days": 3, "cities": ["上海"], "max_per_person": 6000},
    },
    {
        "id": "multi_city_4d",
        "note": "两城 4 天 · 2 人 · 舒适型 · 文化+美食",
        "user": "满意，请按两座城市生成完整行程",
        "state": _multi_state("北京", ["上海", "苏州"], 4, 2, 3000, 8000),
        "expect": {"days": 4, "cities": ["上海", "苏州"], "max_per_person": 8000},
    },
    {
        "id": "tight_budget_2d",
        "note": "预算紧 2 天 · 2 人 · 人均 1500 · 美食",
        "user": "满意，请生成完整行程",
        "state": _state("西安", "成都", 2, 2, 0, 1200, 1500, "food",
                        "economy_hotel", "local", 200, 263),
        "expect": {"days": 2, "cities": ["成都"], "max_per_person": 1500},
    },
    {
        "id": "with_children_3d",
        "note": "带儿童 3 天 · 2 成人 + 1 儿童 · 休闲",
        "user": "满意，请生成完整行程，注意孩子体力",
        "state": _state("北京", "青岛", 3, 2, 1, 3000, 8000, "relaxation",
                        "comfort_hotel", "specialty", 380, 314),
        "expect": {"days": 3, "cities": ["青岛"], "max_per_person": 8000},
    },
    {
        "id": "long_stay_5d",
        "note": "单城 5 天 · 1 人 · 文化 · 考验完整性",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "杭州", 5, 1, 0, 3000, 8000, "culture",
                        "comfort_hotel", "specialty", 400, 538),
        "expect": {"days": 5, "cities": ["杭州"], "max_per_person": 8000},
    },
]
