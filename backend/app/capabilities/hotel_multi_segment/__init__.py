"""多段住宿卡片（skill_name = hotel_multi_segment）

数据结构在 hotel_skill_schema.py，查酒店、核对提交在 hotel_agent_tool.py，
解析酒店原文在 hotel_parser.py，和状态机怎么接在 hotel_flow.py
"""
from app.capabilities.hotel_multi_segment.hotel_agent_tool import (  # 从 app.capabilities.hotel_multi_segment.hotel_agent_tool 导入下面这些
    build_hotel_multi_segment_payload,  # build_hotel_multi_segment_payload（同时查全部住宿段，拼成卡片要的数据）
    hotel_rank,  # hotel_rank（给门店排序用的分数）
    pick_best_hotel,  # pick_best_hotel（从门店里挑一家）
    validate_hotel_multi_submission,  # validate_hotel_multi_submission（核对提交：段在不在、模式和发出去的一不一样）
)  # 导入写完了
from app.capabilities.hotel_multi_segment.hotel_skill_schema import (  # 从 app.capabilities.hotel_multi_segment.hotel_skill_schema 导入下面这些
    HOTEL_MULTI_SEGMENT_SKILL,  # HOTEL_MULTI_SEGMENT_SKILL
    HotelMultiSegmentItem,  # HotelMultiSegmentItem（发给前端的一段住宿（segments 里的一项）：自带）
    HotelMultiSegmentPayload,  # HotelMultiSegmentPayload（发给前端的完整卡片数据）
    HotelMultiSegmentSubmitPayload,  # HotelMultiSegmentSubmitPayload（前端提交的全部选择（每段都选好以后一次提交））
    HotelMultiSegmentSubmitResult,  # HotelMultiSegmentSubmitResult（提交的核对结果（只核对内容对不对，不检查日期））
)  # 导入写完了

__all__ = [  # 声明这个模块对外公开哪些名字
    "HOTEL_MULTI_SEGMENT_SKILL",  # 一项：「HOTEL_MULTI_SEGM…」
    "HotelMultiSegmentItem",  # 一项：「HotelMultiSegmen…」
    "HotelMultiSegmentPayload",  # 一项：「HotelMultiSegmen…」
    "HotelMultiSegmentSubmitPayload",  # 一项：「HotelMultiSegmen…」
    "HotelMultiSegmentSubmitResult",  # 一项：「HotelMultiSegmen…」
    "build_hotel_multi_segment_payload",  # 一项：「build_hotel_mult…」
    "hotel_rank",  # 一项：「hotel_rank」
    "pick_best_hotel",  # 一项：「pick_best_hotel」
    "validate_hotel_multi_submission",  # 一项：「validate_hotel_m…」
]  # 列表写完了