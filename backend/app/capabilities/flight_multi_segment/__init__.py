"""多段航班卡片（skill_name = flight_multi_segment）

数据结构在 flight_skill_schema.py，查航班、核对提交在 flight_agent_tool.py，和状态机怎么接在 flight_flow.py
"""
from app.capabilities.flight_multi_segment.flight_agent_tool import (  # 从 app.capabilities.flight_multi_segment.flight_agent_tool 导入下面这些
    build_flight_multi_segment_payload,  # build_flight_multi_segment_payload（同时查全部段，拼成卡片要的数据）
    validate_flight_submission,  # validate_flight_submission（核对提交的 segment_id 在不在）
)  # 导入写完了
from app.capabilities.flight_multi_segment.flight_skill_schema import (  # 从 app.capabilities.flight_multi_segment.flight_skill_schema 导入下面这些
    FLIGHT_MULTI_SEGMENT_SKILL,  # FLIGHT_MULTI_SEGMENT_SKILL
    FlightMultiSegmentPayload,  # FlightMultiSegmentPayload（发给前端的完整卡片数据）
    FlightSubmitResult,  # FlightSubmitResult（提交的核对结果
)  # 导入写完了

__all__ = [  # 声明这个模块对外公开哪些名字
    "FLIGHT_MULTI_SEGMENT_SKILL",  # 一项：「FLIGHT_MULTI_SEG…」
    "FlightMultiSegmentPayload",  # 一项：「FlightMultiSegme…」
    "FlightSubmitResult",  # 一项：「FlightSubmitResu…」
    "build_flight_multi_segment_payload",  # 一项：「build_flight_mul…」
    "validate_flight_submission",  # 一项：「validate_flight_…」
]  # 列表写完了