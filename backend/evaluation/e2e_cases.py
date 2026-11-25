"""端到端生成评测的场景集（10 条）

每条用例：预置状态（交通、住宿已确认，正等生成行程）+ 用户这一句话 + 期望。

为什么从「行程生成」这一步开始，而不是从需求收集开始
--------------------------------------------------
从需求收集开始要模拟多轮对话和卡片提交，任何一轮模型跑偏都会让后面全跑不成，
测出来的是「模型会不会聊天」，不是「行程生成得好不好」。预置到行程步，能稳定
覆盖真正决定质量的链路：提示词 → 中间件强推提交 → 工具硬校验 → 渲染 → 预算。

两组：
- smoke（3 条）：日常改完快速跑，约 10 分钟；
- full（10 条）：合并前跑，约 35~40 分钟。

场景矩阵
--------
| id | 覆盖点 |
|---|---|
| single_city_3d | 单城 3 天，最常见入口，基线 |
| multi_city_4d | 两城 4 天，城市覆盖和天数分配 |
| tight_budget_2d | 人均 1500，档次匹配 |
| with_children_3d | 带儿童，节奏和亲子友好 |
| long_stay_5d | 5 天单城，完整性不注水 |
| one_day_1d | 1 天极短，不硬凑天数 |
| three_city_6d | 三城 6 天，多城分配 |
| family_elderly_4d | 带老人，节奏慢、少走路 |
| luxury_5d | 高端预算，档次匹配 |
| local_play_2d | 本地游，0 段城际交通 |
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
    *,
    special_needs: str | None = None,
    budget_level: str = "comfort",
    out_start: str = "09:00",
    out_end: str = "13:28",
    back_start: str = "18:30",
    back_end: str = "23:00",
) -> dict:
    """构造一份「交通、住宿、餐饮都已确认」的状态，直接停在行程步

    返程默认放晚上（18:30 开），最后一天白天才能安排活动；
    下午的返程会让下午和晚上都变成「在路上」，模型写的活动会被工具反复退回。
    """
    out_leg = f"{dep}→{dest} G1 {out_start}-{out_end} 二等座{leg_price:.0f}元"
    back_leg = f"{dest}→{dep} G2 {back_start}-{back_end} 二等座{leg_price:.0f}元"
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
            "budget_level": budget_level,
            "travel_styles": [style],
            "special_needs": special_needs,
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
            f"{dep}→{dest}": f"G1 {out_start}-{out_end} 二等座{leg_price:.0f}元",
            f"{dest}→{dep}": f"G2 {back_start}-{back_end} 二等座{leg_price:.0f}元",
        },
        "leg_prices": {f"{dep}→{dest}": leg_price, f"{dest}→{dep}": leg_price},
        "selected_hotels": [f"{dest}（x）：如家，{hotel_price:.0f}元/晚"],
        "stay_prices": {dest: hotel_price},
    }


def _multi_state(
    dep: str,
    cities: list[str],
    days: int,
    adults: int,
    budget_min: float,
    budget_max: float,
    *,
    hotel: str = "comfort_hotel",
) -> dict:
    """多城场景：每城一段交通 + 最后返程，每城住相同晚数"""
    legs: list[str] = []
    leg_selections: dict[str, str] = {}
    leg_prices: dict[str, float] = {}
    prev = dep
    for index, city in enumerate(cities):
        # 第一段（出发地到首城）用长一点的时刻，城际段用短途时刻
        if index == 0:
            text = "G1 09:00-13:28 二等座553元"
            price = 553.0
        else:
            text = "G3 09:00-10:30 二等座50元"
            price = 50.0
        legs.append(f"{prev}→{city} {text}")
        leg_selections[f"{prev}→{city}"] = text
        leg_prices[f"{prev}→{city}"] = price
        prev = city
    legs.append(f"{prev}→{dep} G2 18:30-23:00 二等座520元")
    leg_selections[f"{prev}→{dep}"] = "G2 18:30-23:00 二等座520元"
    leg_prices[f"{prev}→{dep}"] = 520.0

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
            "accommodation_types": [hotel],
            "city_stays": [],
        },
        "auto_confirm": True,
        "selected_transport": "train",
        "selected_accommodation_types": [hotel],
        "selected_food_types": ["specialty"],
        "selected_transport_legs": legs,
        "leg_selections": leg_selections,
        "leg_prices": leg_prices,
        "selected_hotels": [f"{city}（x）：全季，450元/晚" for city in cities],
        "stay_prices": {city: 450.0 for city in cities},
    }


def _local_state(
    city: str,
    days: int,
    adults: int,
    budget_min: float,
    budget_max: float,
    hotel_price: float,
) -> dict:
    """本地游：出发地就是目的地，0 段城际交通"""
    return {
        "current_step": "itinerary_generation",
        "selected_destination": city,
        "user_requirement": {
            "departure_city": city,
            "destination": city,
            "departure_date": D(10),
            "travel_days": days,
            "adult_count": adults,
            "children_count": 0,
            "budget_min": budget_min,
            "budget_max": budget_max,
            "budget_level": "comfort",
            "travel_styles": ["relaxation"],
            "special_needs": None,
            "transport_types": ["local"],
            "food_preferences": ["local"],
            "accommodation_types": ["comfort_hotel"],
            "city_stays": [],
        },
        "auto_confirm": True,
        "selected_transport": "local",
        "selected_accommodation_types": ["comfort_hotel"],
        "selected_food_types": ["local"],
        "selected_transport_legs": [],
        "leg_selections": {},
        "leg_prices": {},
        "selected_hotels": [f"{city}（x）：全季，{hotel_price:.0f}元/晚"],
        "stay_prices": {city: hotel_price},
    }


E2E_CASES: list[dict] = [
    {
        "id": "single_city_3d",
        "set": "smoke",
        "note": "单城 3 天 · 2 人 · 经济型 · 文化",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "上海", 3, 2, 0, 2000, 6000, "culture",
                        "economy_hotel", "specialty", 300, 553),
        "expect": {"days": 3, "cities": ["上海"], "max_per_person": 6000},
    },
    {
        "id": "multi_city_4d",
        "set": "smoke",
        "note": "两城 4 天 · 2 人 · 舒适型 · 文化+美食",
        "user": "满意，请按两座城市生成完整行程",
        "state": _multi_state("北京", ["上海", "苏州"], 4, 2, 3000, 8000),
        "expect": {"days": 4, "cities": ["上海", "苏州"], "max_per_person": 8000},
    },
    {
        "id": "tight_budget_2d",
        "set": "smoke",
        "note": "预算紧 2 天 · 2 人 · 人均 1500 · 美食",
        "user": "满意，请生成完整行程",
        "state": _state("西安", "成都", 2, 2, 0, 1200, 1500, "food",
                        "economy_hotel", "local", 200, 263),
        "expect": {"days": 2, "cities": ["成都"], "max_per_person": 1500},
    },
    {
        "id": "with_children_3d",
        "set": "full",
        "note": "带儿童 3 天 · 2 成人 + 1 儿童 · 休闲",
        "user": "满意，请生成完整行程，注意孩子体力",
        "state": _state("北京", "青岛", 3, 2, 1, 3000, 8000, "relaxation",
                        "comfort_hotel", "specialty", 380, 314),
        "expect": {"days": 3, "cities": ["青岛"], "max_per_person": 8000},
    },
    {
        "id": "long_stay_5d",
        "set": "full",
        "note": "单城 5 天 · 1 人 · 文化 · 考验完整性",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "杭州", 5, 1, 0, 3000, 8000, "culture",
                        "comfort_hotel", "specialty", 400, 538),
        "expect": {"days": 5, "cities": ["杭州"], "max_per_person": 8000},
    },
    {
        "id": "one_day_1d",
        "set": "full",
        "note": "1 天极短 · 1 人 · 经济 · 不硬凑天数",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "天津", 1, 1, 0, 500, 1000, "culture",
                        "economy_hotel", "local", 200, 55,
                        out_start="09:00", out_end="10:30",
                        back_start="18:30", back_end="19:30"),
        "expect": {"days": 1, "cities": ["天津"], "max_per_person": 1000},
    },
    {
        "id": "three_city_6d",
        "set": "full",
        "note": "三城 6 天 · 2 人 · 多城分配",
        "user": "满意，请按三座城市生成完整行程",
        "state": _multi_state("北京", ["上海", "苏州", "杭州"], 6, 2, 4000, 10000),
        "expect": {"days": 6, "cities": ["上海", "苏州", "杭州"], "max_per_person": 10000},
    },
    {
        "id": "family_elderly_4d",
        "set": "full",
        "note": "带老人 4 天 · 2 成人 · 节奏慢少走路",
        "user": "满意，请生成完整行程，老人腿脚不便，节奏慢一点",
        "state": _state("北京", "西安", 4, 2, 0, 3000, 8000, "relaxation",
                        "comfort_hotel", "specialty", 400, 515,
                        special_needs="带老人出行，腿脚不便，少走路、多休息"),
        "expect": {"days": 4, "cities": ["西安"], "max_per_person": 8000},
    },
    {
        "id": "luxury_5d",
        "set": "full",
        "note": "高端 5 天 · 2 人 · 预算宽 · 档次匹配",
        "user": "满意，请生成完整行程",
        "state": _state("北京", "广州", 5, 2, 0, 15000, 30000, "food",
                        "star_hotel", "specialty", 1200, 862,
                        budget_level="luxury"),
        "expect": {"days": 5, "cities": ["广州"], "max_per_person": 30000},
    },
    {
        "id": "local_play_2d",
        "set": "full",
        "note": "本地游 2 天 · 2 人 · 0 段城际交通",
        "user": "满意，请生成完整行程",
        "state": _local_state("北京", 2, 2, 1000, 3000, 350),
        "expect": {"days": 2, "cities": ["北京"], "max_per_person": 3000},
    },
]
