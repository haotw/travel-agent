"""已确认方案后的确定性重选。

用户从住宿、行程或预算步骤说“改坐飞机”“酒店便宜点/好一点”时，不能只让模型回退步骤：
新条件必须和回退、旧结果清理在一次状态更新里完成，否则下一轮仍会读到旧表单和旧缓存。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core.intent import detect_intent, named_cities
from app.services.transport_switch_service import (
    MODE_LABELS,
    bare_mode_switch,
    current_transport_mode,
    detect_transport_switch,
    switch_suggestion,
)
from app.core.state import CLEAR
from app.tools.rollback_tools import ALL_STEPS, rollback_state_update
from app.utils.logger import app_logger


_TRANSPORT_STEP = "transport_planning"
_ACCOMMODATION_STEP = "accommodation_planning"
_SYSTEM_RESUME_PREFIXES = ("我已按卡片", "我已确认全部")

_HOTEL_OBJECTS = (
    "酒店", "住宿", "民宿", "青旅", "青年旅社", "客栈", "旅馆", "宾馆", "房间", "每晚", "一晚",
)
_HOTEL_ACTIONS = (
    "换", "改", "重选", "重新选", "调整", "便宜", "实惠", "省钱", "太贵", "贵了", "降档",
    "好一点", "更好", "住好", "升级", "高档", "豪华", "星级", "不超过", "以内", "以下",
    "至少", "不低于", "靠近", "附近", "不要这家", "换一家",
)
_CHEAPER_WORDS = ("便宜", "实惠", "省钱", "太贵", "贵了", "低一点", "降档", "降一级")
_BETTER_WORDS = ("好一点", "更好", "住好", "升级", "升档", "高档", "豪华", "品质高", "档次高")

_TYPE_PATTERNS = (
    ("youth_hostel", re.compile(r"青年旅社|青年旅舍|青旅|YHA", re.I)),
    ("hostel", re.compile(r"民宿|客栈|公寓")),
    ("economy_hotel", re.compile(r"经济型|经济酒店|快捷酒店|快捷型")),
    ("comfort_hotel", re.compile(r"舒适型|舒适酒店|中档酒店")),
    ("star_hotel", re.compile(r"星级酒店|五星|四星|高端酒店|豪华酒店|高端豪华")),
)
_NEG_TYPE_BEFORE = re.compile(r"(?:不要|不住|不选|取消|放弃|别住|别选)[^，,。；;]{0,3}$")

_LODGING_PRICE_PREFIX = r"(?:(?:酒店|住宿|民宿|客栈|旅馆|宾馆|房间)(?:每晚|一晚|房价|价格|预算)?|(?:每晚|一晚|房价))"
_PRICE_RANGE_PREFIX_RE = re.compile(
    rf"{_LODGING_PRICE_PREFIX}\s*(?:控制在|大约|约)?\s*"
    r"(\d+(?:\.\d+)?)\s*(?:元)?\s*(?:[-~～—到至])\s*"
    r"(\d+(?:\.\d+)?)\s*(?:元)?(?:\s*(?:每晚|一晚|/晚))?"
)
_PRICE_RANGE_SUFFIX_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:元)?\s*(?:[-~～—到至])\s*"
    r"(\d+(?:\.\d+)?)\s*元\s*(?:每晚|一晚|/晚|每夜|/夜)"
)
_PRICE_MAX_BEFORE_RE = re.compile(
    rf"{_LODGING_PRICE_PREFIX}[^，,。；;]{{0,8}}?(?:不要超过|不要高于|不超过|不高于|最多|上限|控制在)\s*"
    r"(\d+(?:\.\d+)?)\s*(?:元)?"
)
_PRICE_MAX_CONTEXT_AFTER_RE = re.compile(
    rf"{_LODGING_PRICE_PREFIX}\s*(?:控制在|大约|约)?\s*(\d+(?:\.\d+)?)\s*(?:元)?\s*(?:以内|以下|封顶)"
)
_PRICE_MAX_UNIT_AFTER_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*元\s*(?:每晚|一晚|/晚|每夜|/夜)\s*(?:以内|以下|封顶)"
)
_PRICE_MAX_SYMBOL_RE = re.compile(
    r"(?:<=|≤|<)\s*(\d+(?:\.\d+)?)\s*(?:元)?(?:\s*(?:每晚|一晚|/晚|每夜|/夜))?"
)
_PRICE_MAX_BARE_RE = re.compile(
    r"(?:不要超过|不要高于|不超过|不高于|最多|上限)\s*(\d+(?:\.\d+)?)\s*(?:元)?"
    r"(?:\s*(?:每晚|一晚|/晚|每夜|/夜))?"
)
_PRICE_MIN_BEFORE_RE = re.compile(
    rf"{_LODGING_PRICE_PREFIX}[^，,。；;]{{0,8}}?(?:至少|不低于)\s*(\d+(?:\.\d+)?)\s*(?:元)?"
)
_PRICE_MIN_CONTEXT_AFTER_RE = re.compile(
    rf"{_LODGING_PRICE_PREFIX}\s*(\d+(?:\.\d+)?)\s*(?:元)?\s*(?:以上|起)"
)
_PRICE_MIN_UNIT_AFTER_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*元\s*(?:每晚|一晚|/晚|每夜|/夜)\s*(?:以上|起)"
)
_UNCHANGED_RE = re.compile(r"保持不变|不变|照旧|不用改|别动")


@dataclass(frozen=True)
class AccommodationIntent:
    requested: bool = False
    accommodation_type: Optional[str] = None
    direction: Optional[str] = None
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    star_min: Optional[float] = None
    target_cities: tuple[str, ...] = ()
    exclude_current: bool = False
    required_tags: tuple[str, ...] = ()
    unsupported_filters: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReplanResult:
    wrote: bool = False
    target_step: Optional[str] = None
    note: str = ""
    ask: str = ""  # 需要反问用户一句（像想换交通，但说得像提问）
    transport_mode: Optional[str] = None
    accommodation: AccommodationIntent = field(default_factory=AccommodationIntent)


def _step_at_or_after(state: dict, target: str) -> bool:
    current = str((state or {}).get("current_step") or "requirement_collection")
    try:
        return ALL_STEPS.index(current) >= ALL_STEPS.index(target)
    except ValueError:
        return False


def _explicit_accommodation_type(text: str) -> Optional[str]:
    """取最后一个没有被否定的住宿类型，“不要星级酒店，换民宿”得到民宿。"""
    hits: list[tuple[int, str]] = []
    for kind, pattern in _TYPE_PATTERNS:
        for match in pattern.finditer(text):
            before = text[max(0, match.start() - 8):match.start()]
            if _NEG_TYPE_BEFORE.search(before):
                continue
            hits.append((match.start(), kind))
    return max(hits, default=(-1, None))[1]


def _price_bounds(text: str) -> tuple[Optional[float], Optional[float]]:
    # 区间必须带“每晚/房价/酒店价格”等前缀，或带明确的“元/晚”后缀。
    # “每人预算 3000-8000 元”是整趟旅行预算，绝不能再当成酒店每晚价格。
    ranged = _PRICE_RANGE_PREFIX_RE.search(text) or _PRICE_RANGE_SUFFIX_RE.search(text)
    if ranged:
        first, second = float(ranged.group(1)), float(ranged.group(2))
        return min(first, second), max(first, second)
    maximum = (_PRICE_MAX_BEFORE_RE.search(text) or _PRICE_MAX_CONTEXT_AFTER_RE.search(text)
               or _PRICE_MAX_UNIT_AFTER_RE.search(text) or _PRICE_MAX_SYMBOL_RE.search(text)
               or _PRICE_MAX_BARE_RE.search(text))
    minimum = (_PRICE_MIN_BEFORE_RE.search(text) or _PRICE_MIN_CONTEXT_AFTER_RE.search(text)
               or _PRICE_MIN_UNIT_AFTER_RE.search(text))
    return (
        float(minimum.group(1)) if minimum else None,
        float(maximum.group(1)) if maximum else None,
    )


def _stay_cities(state: dict) -> list[str]:
    from app.core.trip_schedule import ordered_play_cities

    req = (state or {}).get("user_requirement") or {}
    destination = str((state or {}).get("selected_destination") or req.get("destination") or "")
    return ordered_play_cities(str(req.get("departure_city") or ""), destination)


def _target_cities(state: dict, text: str) -> tuple[str, ...]:
    req = (state or {}).get("user_requirement") or {}
    stays = _stay_cities(state)
    mentioned = [city for city in named_cities(text, str(req.get("departure_city") or "")) if city in stays]
    out: list[str] = []
    for city in mentioned:
        start = text.find(city) + len(city)
        if _UNCHANGED_RE.search(text[start:start + 10]):
            continue
        out.append(city)
    return tuple(dict.fromkeys(out))


def parse_accommodation_intent(state: dict, text: str) -> AccommodationIntent:
    raw = str(text or "").strip()
    if (not raw or raw.startswith(_SYSTEM_RESUME_PREFIXES)
            or not _step_at_or_after(state, _ACCOMMODATION_STEP)):
        return AccommodationIntent()
    price_min, price_max = _price_bounds(raw)
    has_object = any(word in raw for word in _HOTEL_OBJECTS)
    has_action = any(word in raw for word in _HOTEL_ACTIONS)
    at_accommodation_step = str((state or {}).get("current_step") or "") == _ACCOMMODATION_STEP
    # 已经回到住宿步骤后，“便宜点”“再好一点”本身就有明确上下文；后续步骤则仍要求说出住宿对象，
    # 避免把“餐厅便宜点”“交通好一点”误判成酒店重查。
    if not (has_object or at_accommodation_step) or not (
        has_action or price_min is not None or price_max is not None or _explicit_accommodation_type(raw)
    ):
        return AccommodationIntent()

    direction = "cheaper" if any(word in raw for word in _CHEAPER_WORDS) else None
    if any(word in raw for word in _BETTER_WORDS):
        direction = "better"
    accommodation_type = _explicit_accommodation_type(raw)
    star_match = re.search(r"([3-5三四五])\s*星", raw)
    star_min = None
    if star_match:
        star_min = float({"三": 3, "四": 4, "五": 5}.get(star_match.group(1), star_match.group(1)))
        accommodation_type = accommodation_type or "star_hotel"
    elif direction == "better":
        star_min = 4.5

    unsupported: list[str] = []
    if any(word in raw for word in ("地铁附近", "离地铁近", "靠近地铁", "市中心", "商圈附近", "景点附近")):
        unsupported.append("位置/距离")
    required_tags = tuple(tag for tag, words in (
        ("免费取消", ("免费取消", "可取消")),
        ("含早餐", ("含早餐", "带早餐")),
        ("停车场", ("停车场", "免费停车")),
    ) if any(word in raw for word in words))

    return AccommodationIntent(
        requested=True,
        accommodation_type=accommodation_type,
        direction=direction,
        price_min=price_min,
        price_max=price_max,
        star_min=star_min,
        target_cities=_target_cities(state, raw),
        exclude_current=any(word in raw for word in ("换一家", "不要这家", "别住这家", "其他酒店")),
        required_tags=required_tags,
        unsupported_filters=tuple(unsupported),
    )


def _selected_hotel_names(state: dict) -> dict[str, list[str]]:
    """从已确认展示文本取当前门店名，只用于“换一家”的排除条件。"""
    out: dict[str, list[str]] = {}
    for line in (state or {}).get("selected_hotels") or []:
        text = str(line)
        city = next((name for name in _stay_cities(state) if text.startswith(name)), "")
        match = re.search(r"：([^，,]+)", text)
        if city and match:
            out.setdefault(city, []).append(match.group(1).strip())
    return out


def _accommodation_update(state: dict, intent: AccommodationIntent) -> tuple[dict, dict, str]:
    req = dict((state or {}).get("user_requirement") or {})
    existing = copy.deepcopy((state or {}).get("accommodation_search_preferences") or {})
    default = dict(existing.get("default") or {})
    cities = {str(k): dict(v or {}) for k, v in (existing.get("cities") or {}).items()}
    current_type = str((req.get("accommodation_types") or ["any_hotel"])[0])

    # 新的明确房价要求替代旧价格条件，而不是与旧的城市级上限继续叠加。
    # 城市覆盖项用 None 显式盖住旧的全局条件，_segments 合并后会把 None 当作“无该边界”。
    if intent.price_min is not None or intent.price_max is not None:
        targets_for_reset = list(intent.target_cities)
        if targets_for_reset:
            for city in targets_for_reset:
                old = dict(cities.get(city) or {})
                old.update({"price_min": None, "price_max": None, "direction": "default"})
                cities[city] = old
        else:
            for key in ("price_min", "price_max", "direction"):
                default.pop(key, None)
            for city, old_value in list(cities.items()):
                old = dict(old_value or {})
                for key in ("price_min", "price_max", "direction"):
                    old.pop(key, None)
                cities[city] = old

    requested_type = intent.accommodation_type
    if not requested_type and intent.direction == "cheaper" and current_type == "star_hotel":
        requested_type = "economy_hotel"
    if not requested_type and intent.direction == "better":
        requested_type = "star_hotel"

    criteria: dict[str, Any] = {}
    if requested_type:
        criteria["type"] = requested_type
    if intent.direction:
        criteria["direction"] = intent.direction
    if intent.price_min is not None:
        criteria["price_min"] = intent.price_min
    if intent.price_max is not None:
        criteria["price_max"] = intent.price_max
    if intent.star_min is not None:
        criteria["star_min"] = intent.star_min
    if intent.required_tags:
        criteria["required_tags"] = list(intent.required_tags)

    targets = list(intent.target_cities)
    if targets:
        for city in targets:
            cities[city] = {**cities.get(city, {}), **criteria}
    else:
        default.update(criteria)
        if requested_type:
            req["accommodation_types"] = [requested_type]

    # “便宜点”没有明确数字时，以已确认每晚价作为各城市严格上限；基线必须在清空旧选择前保存。
    prices: dict[str, float] = {}
    for key, value in ((state or {}).get("stay_prices") or {}).items():
        try:
            price = float(value or 0)
        except (TypeError, ValueError):
            continue
        if price > 0:
            prices[str(key)] = price
    if intent.direction == "cheaper" and intent.price_max is None:
        for city in (targets or _stay_cities(state)):
            if city in prices:
                cities[city] = {**cities.get(city, {}), "price_max": max(0.0, prices[city] - 0.01)}

    if intent.exclude_current:
        names = _selected_hotel_names(state)
        for city in (targets or _stay_cities(state)):
            if names.get(city):
                old = list(cities.get(city, {}).get("excluded_names") or [])
                cities[city] = {**cities.get(city, {}), "excluded_names": list(dict.fromkeys(old + names[city]))}

    prefs = {
        "source": "explicit_user_replan",
        "default": default,
        "cities": cities,
        # 本轮只改这些城市；查询层可据此复用未修改城市的候选。空列表表示全局重查。
        "affected_cities": targets,
    }
    label = {"any_hotel": "不限", "economy_hotel": "经济型", "comfort_hotel": "舒适型",
             "star_hotel": "高端豪华", "hostel": "民宿", "youth_hostel": "青年旅社"}.get(requested_type or "", "")
    parts = [p for p in (
        "更便宜" if intent.direction == "cheaper" else "品质更高" if intent.direction == "better" else "",
        label,
        f"每晚不低于 {intent.price_min:g} 元" if intent.price_min is not None else "",
        f"每晚不超过 {intent.price_max:g} 元" if intent.price_max is not None else "",
        "更换其他门店" if intent.exclude_current else "",
        f"要求{'、'.join(intent.required_tags)}" if intent.required_tags else "",
    ) if p]
    scope = "、".join(targets) if targets else "全部住宿城市"
    note = f"已按您的要求重新查询{scope}：{'，'.join(parts) or '调整住宿条件'}。"
    if intent.unsupported_filters:
        note += (
            f" 当前酒店数据源未返回{'、'.join(intent.unsupported_filters)}字段，"
            "本轮不会假称已按这些条件筛选；可先从价格、类型和星级候选中选择。"
        )
    return req, prefs, note


def _backup(state: dict) -> dict:
    fields = {
        "current_step",
        "user_requirement",
        "selected_transport",
        "selected_transport_legs",
        "leg_selections",
        "leg_prices",
        "leg_modes",
        "leg_search_preferences",
        "selected_accommodation_types",
        "selected_hotels",
        "stay_prices",
        "accommodation_search_preferences",
        "selected_food_types",
        "itinerary",
        "itinerary_body",
        "budget",
    }
    return copy.deepcopy({key: (state or {}).get(key) for key in fields})


def fresh_form_reset_update() -> dict:
    """完整结构化表单开始一份新规划：清空旧 checkpoint 的规划产物并回到需求收集。"""
    update = rollback_state_update("requirement_collection")
    update.update({
        "auto_confirm": None,
        "trip_form": None,
        "pending_destination": None,
        "replan_backup": None,
    })
    return update


async def reset_for_form_submission(agent: Any, config: dict, state: dict) -> bool:
    """旧会话收到完整表单时原子重置；新会话没有状态时无需预写 checkpoint。"""
    if not state:
        return False
    from app.services.state_writer import write_state
    await write_state(agent, config, fresh_form_reset_update())
    app_logger.info("🆕 收到完整旅行表单：已清除旧规划状态，从需求收集重新开始")
    return True


async def apply_replan_request(
    agent: Any, config: dict, state: dict, content: str, *, form_submission: bool = False,
) -> ReplanResult:
    """识别跨步骤交通/住宿修改，并一次写入新条件、回退步骤、清理旧结果。"""
    from app.services.state_writer import write_state  # 统一写状态入口：Ambiguous update 有兜底

    raw = str(content or "").strip()
    if form_submission:  # 完整表单是新规划，不是对旧行程的交通/住宿局部修改
        return ReplanResult()
    # 卡片提交接口为了续跑状态机，会拼一条内部“用户消息”，里面含车次时刻和“推荐住宿”。
    # 它不是用户新提出的修改要求，绝不能交给价格/交通重选解析器。
    if not raw or raw.startswith(_SYSTEM_RESUME_PREFIXES):
        return ReplanResult()
    if any(word in raw for word in ("恢复原方案", "恢复之前方案", "用回原方案", "还是原来的方案")):
        backup = copy.deepcopy((state or {}).get("replan_backup") or {})
        if backup:
            for key in ("itinerary", "itinerary_body", "budget"):
                if backup.get(key) is None:
                    backup[key] = CLEAR
            backup["replan_backup"] = None
            await write_state(agent, config, backup)
            app_logger.info(f"↩️ 已恢复重选前方案，步骤={backup.get('current_step')}")
            return ReplanResult(
                wrote=True,
                target_step=str(backup.get("current_step") or state.get("current_step") or ""),
                note="已恢复重选前的交通与住宿方案。",
            )
    current_mode = current_transport_mode(state)
    transport_mode = detect_transport_switch(raw, current_mode)
    intent = detect_intent(raw)
    # 用户只说「回到交通规划/重新选交通」、没指定方式时，也要确定性回退：
    # 不能靠模型自己想起来调 go_back_to_transport（同一句话两次跑，模型可能一次调一次不调）。
    # 要求句子里真的带交通词，避免把「重新选目的地」误判成回交通步。
    _TRANSPORT_WORDS = ("交通", "高铁", "动车", "火车", "飞机", "航班", "自驾", "驾车")
    wants_back_transport = intent.wants_back("transport") and any(word in raw for word in _TRANSPORT_WORDS)
    # 只提了方式词（"飞机吧""那就高铁"）也算换；但"飞机场怎么去""航班几点"这种提问不算，
    # 以前只看 transport_mode，任何提到"飞机"的话都会被当成换交通
    bare_switch = bare_mode_switch(raw, current_mode) if transport_mode else None
    has_switch_verb = any(word in raw for word in ("换成", "改坐", "改乘", "换坐", "换乘", "坐", "乘"))
    wants_transport = bool(
        _step_at_or_after(state, _TRANSPORT_STEP)
        and (wants_back_transport or bare_switch or (transport_mode and has_switch_verb))
    )
    accommodation = parse_accommodation_intent(state, raw)
    if not wants_transport and not accommodation.requested:
        # 说得像"想换交通"又像在提问（"飞机呢""飞机快吗"）：反问一句，不猜、不改状态
        advice = switch_suggestion(raw, current_mode) if _step_at_or_after(state, _TRANSPORT_STEP) else None
        if advice:
            app_logger.info(f"❓ 用户像是想换交通，先反问确认：{raw[:40]}")
            return ReplanResult(ask=advice)
        return ReplanResult()

    target_step = _TRANSPORT_STEP if wants_transport else _ACCOMMODATION_STEP
    update = rollback_state_update(target_step)
    update["replan_backup"] = _backup(state)
    req = dict((state or {}).get("user_requirement") or {})
    note_parts: list[str] = []

    if wants_transport:
        if transport_mode:  # 明确说了改成哪种交通方式
            req["transport_types"] = [transport_mode]
            note_parts.append(f"已把交通方式改为「{MODE_LABELS[transport_mode]}」并重新查询。")
        else:  # 只说要重选、没指定方式：保持原方式，回退到交通步重选
            note_parts.append("已回到交通规划，请重新选择交通方式。")

    if accommodation.requested:
        req, prefs, note = _accommodation_update({**state, "user_requirement": req}, accommodation)
        update["accommodation_search_preferences"] = prefs
        note_parts.append(note)

    update["user_requirement"] = req
    await write_state(agent, config, update)
    app_logger.info(
        f"🔁 原子重选：{state.get('current_step')} → {target_step}；"
        f"transport={transport_mode or '-'} accommodation={accommodation}"
    )
    return ReplanResult(
        wrote=True,
        target_step=target_step,
        note=" ".join(note_parts),
        transport_mode=transport_mode,
        accommodation=accommodation,
    )


__all__ = [
    "AccommodationIntent",
    "ReplanResult",
    "parse_accommodation_intent",
    "apply_replan_request",
    "fresh_form_reset_update",
    "reset_for_form_submission",
]
