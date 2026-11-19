"""IP-002：段级高铁重查、车站归属与候选版本测试。"""
import pytest

from app.capabilities.train_multi_segment import train_agent_tool as tool
from app.capabilities.train_multi_segment import train_flow as flow
from app.capabilities.train_multi_segment.train_agent_tool import requery_train_segment, validate_train_submission
from app.capabilities.train_multi_segment.train_flow import _filter_for_criteria, ensure_train_requery_payload
from app.capabilities.train_multi_segment.train_skill_schema import (
    StationOption, TrainLeg, TrainMultiSegmentPayload, TrainOption, TrainSearchCriteria, TrainSegment,
    TrainSubmitPayload, TrainSubmitSelection,
)


def option(no: str, start: str, start_station: str = "北京南", end_station: str = "上海虹桥",
           status: str = "有票") -> TrainOption:
    return TrainOption(trainNo=no, startTime=start, endTime="14:00", startStation=start_station,
                       endStation=end_station, duration="04:30", price=553, seatType="二等座",
                       ticketStatus=status, option_id=f"{no}-{start}-{end_station}")


def segment(sid: str = "s1", version: int = 1) -> TrainSegment:
    trains = [option("G1", "07:00"), option("G3", "09:30"), option("G5", "10:30"), option("G7", "12:00")]
    return TrainSegment(segment_id=sid, **{"from": "北京", "to": "上海"}, date="2026-11-27",
                        candidate_version=version, train_list=trains[:2], full_train_list=trains,
                        from_station_options=[StationOption(name="北京南", code="VNP")],
                        to_station_options=[StationOption(name="上海虹桥", code="AOH")])


@pytest.mark.asyncio
async def test_time_range_refreshes_only_current_segment():
    key = "ip002-time"
    first, second = segment("s1"), segment("s2")
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[first, second]), key)
    result = await requery_train_segment(key, "s1", 1, TrainSearchCriteria(
        departure_time_start="09:00", departure_time_end="11:00"))
    assert result.code == "OK" and result.segment.candidate_version == 2
    assert [x.startTime for x in result.segment.train_list] == ["09:30", "10:30"]
    cached = tool.get_cached_payload(key)
    assert cached.segments[1] is second and cached.segments[1].candidate_version == 1


@pytest.mark.asyncio
async def test_no_match_is_not_query_failure_and_keeps_criteria():
    key = "ip002-no-match"
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[segment()]), key)
    criteria = TrainSearchCriteria(departure_time_start="02:00", departure_time_end="03:00")
    result = await requery_train_segment(key, "s1", 1, criteria)
    assert not result.ok and result.code == "NO_MATCH"
    assert result.segment.criteria.departure_time_start == "02:00"
    assert result.segment.candidate_version == 2 and result.segment.train_list == []


@pytest.mark.asyncio
async def test_invalid_station_cannot_change_route_city():
    key = "ip002-invalid-station"
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[segment()]), key)
    result = await requery_train_segment(key, "s1", 1, TrainSearchCriteria(to_station_code="JNK"))
    assert result.code == "INVALID_STATION"
    assert tool.get_cached_payload(key).segments[0].candidate_version == 1


@pytest.mark.asyncio
async def test_query_failure_preserves_old_candidates(monkeypatch):
    class BrokenTool:
        async def ainvoke(self, _args):
            raise TimeoutError("timeout")

    key = "ip002-failed"
    old = segment()
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[old]), key)
    monkeypatch.setattr(tool, "_QUERY_TOOL", BrokenTool())
    result = await requery_train_segment(key, "s1", 1, TrainSearchCriteria(from_station_code="VNP"))
    assert result.code == "QUERY_FAILED"
    cached = tool.get_cached_payload(key).segments[0]
    assert cached.candidate_version == 1 and cached.train_list == old.train_list


def test_old_card_submission_is_rejected_before_option_lookup():
    key = "ip002-stale"
    current = segment(version=2)
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[current]), key)
    payload = TrainSubmitPayload(segments=[TrainSubmitSelection(
        segment_id="s1", candidate_version=1, option_id=current.train_list[0].option_id,
        trainNo=current.train_list[0].trainNo)])
    result = validate_train_submission(payload, key)
    assert result.code == "STALE_CANDIDATE"


def test_auto_filter_honors_explicit_time_and_station():
    current = segment()
    criteria = TrainSearchCriteria(from_station_code="VNP", to_station_code="AOH",
                                   departure_time_start="09:00", departure_time_end="11:00")
    matched = _filter_for_criteria(current, criteria)
    assert [x.startTime for x in matched] == ["09:30"]  # 当前展示列表只有 G1/G3，不能偷选 07:00


@pytest.mark.asyncio
async def test_no_available_ticket_is_distinct():
    key = "ip002-no-ticket"
    current = segment()
    unavailable = option("G9", "09:45", status="无票")
    current.full_train_list = [unavailable]
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[current]), key)
    result = await requery_train_segment(key, "s1", 1, TrainSearchCriteria(
        departure_time_start="09:00", departure_time_end="10:00"))
    assert result.code == "NO_AVAILABLE_TICKET" and len(result.segment.train_list) == 1


@pytest.mark.asyncio
async def test_invalid_time_range_does_not_mutate_version():
    key = "ip002-invalid-time"
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[segment()]), key)
    result = await requery_train_segment(key, "s1", 1, TrainSearchCriteria(
        departure_time_start="11:00", departure_time_end="09:00"))
    assert result.code == "INVALID_CRITERIA"
    assert tool.get_cached_payload(key).segments[0].candidate_version == 1


def test_real_station_tool_result_parser_keeps_name_and_code():
    parsed = tool._parse_station_options('[{"station_name":"北京南","station_code":"VNP"},'
                                         '{"station_name":"北京西","station_code":"BXP"}]')
    assert [(x.name, x.code) for x in parsed] == [("北京南", "VNP"), ("北京西", "BXP")]


def test_station_parser_unwraps_mcp_text_content_instead_of_showing_metadata_keys():
    raw = {
        "content": [{
            "type": "text",
            "text": '[{"station_name":"北京","station_code":"BJP"},'
                    '{"station_name":"北京南","station_code":"VNP"}]',
            "id": "station-result-1",
        }]
    }
    parsed = tool._parse_station_options(raw)
    assert [(x.name, x.code) for x in parsed] == [("北京", "BJP"), ("北京南", "VNP")]
    assert not {"type", "text", "id"} & {x.name for x in parsed}


def test_station_parser_accepts_mcp_content_objects_and_rejects_metadata_only_blocks():
    class ContentBlock:
        def __init__(self, text: str):
            self.type = "text"
            self.text = text
            self.id = "block-id"

    class ToolResult:
        def __init__(self, content):
            self.content = content

    parsed = tool._parse_station_options(ToolResult([
        ContentBlock('[{"name":"上海虹桥","code":"AOH"}]'),
        {"type": "text", "text": "not station json", "id": "metadata-only"},
    ]))
    assert [(x.name, x.code) for x in parsed] == [("上海虹桥", "AOH")]


def test_station_parser_still_accepts_name_to_code_mapping():
    parsed = tool._parse_station_options({"北京南": "VNP", "北京西": "BXP"})
    assert [(x.name, x.code) for x in parsed] == [("北京南", "VNP"), ("北京西", "BXP")]


def test_station_parser_accepts_city_keyed_nested_records():
    parsed = tool._parse_station_options({
        "北京": [{"station_name": "北京", "station_code": "BJP"},
                 {"station_name": "北京南", "station_code": "VNP"}]
    })
    assert [(x.name, x.code) for x in parsed] == [("北京", "BJP"), ("北京南", "VNP")]


@pytest.mark.asyncio
async def test_legacy_dirty_station_cache_is_rebuilt_from_current_conversation(monkeypatch):
    key = "ip002-legacy-stations"
    dirty = segment()
    dirty.from_station_options = [StationOption(name="type", code="TEXT")]
    dirty.to_station_options = [StationOption(name="id", code="META")]
    tool._PAYLOAD_CACHE.store(TrainMultiSegmentPayload(segments=[dirty]), key)

    async def fake_state(_conversation_id):
        return None, {}, {"current_step": "transport_planning"}

    rebuilt = segment()

    async def fake_build(_legs, cache_key=None):
        assert cache_key == key
        return TrainMultiSegmentPayload(segments=[rebuilt])

    monkeypatch.setattr(flow, "get_agent_and_state", fake_state)
    monkeypatch.setattr(flow, "_legs_with_dates",
                        lambda _state: [TrainLeg(from_="北京", to="上海", travel_date="2026-11-27")])
    monkeypatch.setattr(flow, "build_train_multi_segment_payload", fake_build)

    payload = await ensure_train_requery_payload(key)
    assert payload is not None
    assert [(x.name, x.code) for x in payload.segments[0].from_station_options] == [("北京南", "VNP")]
    assert tool.get_cached_payload(key) is payload
