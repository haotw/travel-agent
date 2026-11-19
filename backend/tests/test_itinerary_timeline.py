"""IP-001：交通日完整日期时间、结构化城市与代码交通条目回归测试。"""
from datetime import datetime, timedelta, timezone

from app.tools.itinerary_tools import ItineraryBody, _apply_frames, _slot_plan
from app.services.itinerary_render import _render_itinerary_body
from app.services.itinerary_plan_service import _plan_from_structure
from app.services.quality_check_service import spatiotemporal_issues


TZ = timezone(timedelta(hours=8))


def leg(segment_id: str, code: str, origin: str, destination: str, departure: str, arrival: str,
        *, frame_date: str | None = None) -> dict:
    dep = datetime.fromisoformat(departure).astimezone(TZ)
    arr = datetime.fromisoformat(arrival).astimezone(TZ)
    return {
        "segment_id": segment_id, "code": code, "from": origin, "to": destination,
        "dep": dep.strftime("%H:%M"), "arr": arr.strftime("%H:%M"),
        "departure_at": dep.isoformat(), "arrival_at": arr.isoformat(),
        "frame_date": frame_date or dep.date().isoformat(),
        "dep_slot": 0 if dep.hour < 11 else 1 if dep.hour < 14 else 2 if dep.hour < 18 else 3,
        "arr_slot": 0 if arr.hour < 11 else 1 if arr.hour < 14 else 2 if arr.hour < 18 else 3,
        "rest": "二等座575元",
    }


def activity(at: str, city: str, title: str, kind: str = "attraction") -> dict:
    return {"start_time": at, "end_time": "", "city": city, "type": kind,
            "title": title, "content": f"在{city}安排{title}，按实际开放时间游览并预留充足步行和休息时间"}


def titles(day: dict, slot: str) -> list[str]:
    return [str(x.get("title") or "") for x in day.get(slot) or []]


def test_afternoon_departure_evening_arrival_shanghai_tianjin():
    train = leg("s2", "G748", "上海", "天津", "2026-11-27T13:26:00+08:00", "2026-11-27T18:25:00+08:00")
    raw = {"day": 3, "city": "天津", "morning": [activity("09:00", "上海", "上海博物馆")],
           "noon": [activity("12:00", "上海", "午餐")],
           "afternoon": [activity("15:00", "上海", "咖啡馆")],
           "evening": [activity("18:00", "天津", "古文化街"), activity("19:00", "天津", "酒店入住")],
           "tips": ["提前核实景点开放时间并携带身份证件，换城当天注意保管行李"]}
    days, _ = _apply_frames([raw], {3: [train]}, "北京")
    day = days[0]
    assert titles(day, "morning") == ["上海博物馆"]
    assert "G748 上海→天津" in titles(day, "noon")
    assert day["afternoon"] == []
    assert titles(day, "evening") == ["酒店入住"]
    assert day["day_type"] == "transfer" and day["origin_city"] == "上海" and day["destination_city"] == "天津"
    body = ItineraryBody.model_validate({"days": [day]}, context={"travel_days": 0, "home": "北京",
                                                                   "return_code": "", "local": False,
                                                                   "frames": {3: [train]}})
    assert body.days[0].transport_segment_ids == ["s2"]


def test_morning_departure_afternoon_arrival_beijing_shanghai():
    train = leg("s1", "G1", "北京", "上海", "2026-11-20T10:00:00+08:00", "2026-11-20T14:35:00+08:00")
    raw = {"day": 1, "city": "上海", "morning": [activity("08:00", "北京", "早餐")],
           "noon": [activity("12:00", "北京", "车站午餐")],
           "afternoon": [activity("14:00", "上海", "外滩"), activity("15:00", "上海", "酒店入住")],
           "evening": [], "tips": ["提示"]}
    day = _apply_frames([raw], {1: [train]}, "北京")[0][0]
    assert "G1 北京→上海" in titles(day, "morning")
    assert day["noon"] == []
    assert titles(day, "afternoon") == ["酒店入住"]


def test_evening_departure_keeps_both_sides_only_outside_transit():
    train = leg("s3", "C2602", "天津", "北京", "2026-11-23T20:00:00+08:00", "2026-11-23T20:40:00+08:00")
    raw = {"day": 4, "city": "天津", "morning": [], "noon": [], "afternoon": [],
           "evening": [activity("19:00", "天津", "晚餐"), activity("20:10", "天津", "逛街"),
                       activity("21:00", "北京", "回家")], "tips": ["提示"]}
    day = _apply_frames([raw], {4: [train]}, "上海")[0][0]
    assert titles(day, "evening") == ["晚餐", "C2602 天津→北京", "回家"]


def test_return_home_removes_everything_after_departure():
    train = leg("s3", "C2604", "天津", "北京", "2026-11-23T12:24:00+08:00", "2026-11-23T12:46:00+08:00")
    raw = {"day": 4, "city": "天津", "morning": [activity("09:00", "天津", "早餐")],
           "noon": [activity("11:30", "天津", "退房"), activity("13:00", "北京", "景点")],
           "afternoon": [activity("15:00", "北京", "公园")], "evening": [activity("19:00", "北京", "夜游")],
           "tips": ["提示"]}
    day = _apply_frames([raw], {4: [train]}, "北京")[0][0]
    assert titles(day, "noon") == ["退房", "C2604 天津→北京"]
    assert day["afternoon"] == [] and day["evening"] == []


def test_structured_city_catches_place_without_city_name():
    train = leg("s2", "G748", "上海", "天津", "2026-11-27T13:26:00+08:00", "2026-11-27T18:25:00+08:00")
    raw = {"day": 3, "city": "天津", "morning": [activity("09:00", "天津", "古文化街")],
           "noon": [], "afternoon": [], "evening": [], "tips": ["提示"]}
    day = _apply_frames([raw], {3: [train]}, "北京")[0][0]
    assert day["morning"] == []


def test_cross_midnight_uses_full_datetimes():
    base = leg("s1", "D8", "上海", "北京", "2026-11-20T23:00:00+08:00", "2026-11-21T05:30:00+08:00")
    next_day = {**base, "frame_date": "2026-11-21"}
    raw = [
        {"day": 1, "city": "上海", "morning": [], "noon": [], "afternoon": [],
         "evening": [activity("22:00", "上海", "候车"), activity("23:30", "上海", "夜游")], "tips": ["提示"]},
        {"day": 2, "city": "北京", "morning": [activity("04:00", "北京", "早餐"), activity("06:00", "北京", "抵达休整")],
         "noon": [], "afternoon": [], "evening": [], "tips": ["提示"]},
    ]
    days, _ = _apply_frames(raw, {1: [base], 2: [next_day]}, "杭州")
    assert titles(days[0], "evening") == ["候车", "D8 上海→北京"]
    assert titles(days[1], "morning") == ["抵达休整"]
    assert _slot_plan([next_day], "杭州")["need"][0] == "opt"


def test_model_transfer_is_removed_and_confirmed_transfer_is_unique():
    train = leg("s2", "G748", "上海", "天津", "2026-11-27T13:26:00+08:00", "2026-11-27T18:25:00+08:00")
    fake = {"start_time": "13:00", "end_time": "", "city": "上海", "type": "transfer",
            "title": "乘高铁前往天津", "content": "乘高铁前往天津"}
    raw = {"day": 3, "city": "天津", "morning": [], "noon": [fake], "afternoon": [], "evening": [], "tips": ["提示"]}
    day = _apply_frames([raw], {3: [train]}, "北京")[0][0]
    transfers = [x for key in ("morning", "noon", "afternoon", "evening") for x in day[key]
                 if x.get("type") == "transfer"]
    assert len(transfers) == 1
    assert transfers[0]["segment_id"] == "s2" and transfers[0]["title"] == "G748 上海→天津"


def test_render_list_and_quality_share_structured_activity_city():
    train = leg("s2", "G748", "上海", "天津", "2026-11-27T13:26:00+08:00", "2026-11-27T18:25:00+08:00")
    raw = {"day": 3, "city": "天津", "morning": [activity("09:00", "上海", "上海博物馆")],
           "noon": [], "afternoon": [], "evening": [activity("19:00", "天津", "古文化街")],
           "tips": ["提前核实开放时间并携带身份证件"]}
    day = _apply_frames([raw], {3: [train]}, "北京")[0][0]
    text = _render_itinerary_body([day], {}, {}, [], [])
    plan = _plan_from_structure([day])
    spots = [spot for item in plan.itinerary_list[0].itinerary for spot in item.scenic_spots_list]
    assert "上海博物馆" in text and "古文化街" in text
    assert {spot.city for spot in spots if spot.activity_type != "transfer"} == {"上海", "天津"}
    assert spatiotemporal_issues([day]) == []
