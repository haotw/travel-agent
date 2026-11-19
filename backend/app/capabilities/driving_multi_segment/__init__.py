"""多段自驾卡片（skill_name = driving_multi_segment）

数据结构在 driving_skill_schema.py，查路线、核对提交在 driving_agent_tool.py，和状态机怎么接在 driving_flow.py
"""
from app.capabilities.driving_multi_segment.driving_agent_tool import (  # 从 app.capabilities.driving_multi_segment.driving_agent_tool 导入下面这些
    build_driving_multi_segment_payload,  # build_driving_multi_segment_payload（同时查全部段，拼成卡片要的数据）
    validate_driving_submission,  # validate_driving_submission（只是确认：核对 segment_id 在不在）
)  # 导入写完了
from app.capabilities.driving_multi_segment.driving_skill_schema import (  # 从 app.capabilities.driving_multi_segment.driving_skill_schema 导入下面这些
    DRIVING_MULTI_SEGMENT_SKILL,  # DRIVING_MULTI_SEGMENT_SKILL
    DrivingMultiSegmentPayload,  # DrivingMultiSegmentPayload（发给前端的完整卡片数据）
    DrivingSubmitResult,  # DrivingSubmitResult（提交的核对结果
)  # 导入写完了

__all__ = [  # 声明这个模块对外公开哪些名字
    "DRIVING_MULTI_SEGMENT_SKILL",  # 一项：「DRIVING_MULTI_SE…」
    "DrivingMultiSegmentPayload",  # 一项：「DrivingMultiSegm…」
    "DrivingSubmitResult",  # 一项：「DrivingSubmitRes…」
    "build_driving_multi_segment_payload",  # 一项：「build_driving_mu…」
    "validate_driving_submission",  # 一项：「validate_driving…」
]  # 列表写完了