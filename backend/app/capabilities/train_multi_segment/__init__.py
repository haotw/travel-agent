"""多段高铁卡片（skill_name = train_multi_segment）

数据结构在 train_skill_schema.py，查车次、核对提交在 train_agent_tool.py，和状态机怎么接在 train_flow.py
"""
from app.capabilities.train_multi_segment.train_agent_tool import (  # 从 app.capabilities.train_multi_segment.train_agent_tool 导入下面这些
    build_train_multi_segment_payload,  # build_train_multi_segment_payload
    train_score,  # train_score（给一趟车打分：历时（分钟）+ 票价/10（1 分钟大约算 0.1 元））
    validate_train_submission,  # validate_train_submission（核对提交的 segment_id 在不在）
)  # 导入写完了
from app.capabilities.train_multi_segment.train_skill_schema import (  # 从 app.capabilities.train_multi_segment.train_skill_schema 导入下面这些
    TRAIN_MULTI_SEGMENT_SKILL,  # TRAIN_MULTI_SEGMENT_SKILL
    TrainMultiSegmentPayload,  # TrainMultiSegmentPayload（发给前端的完整卡片数据）
    TrainSubmitResult,  # TrainSubmitResult（提交的核对结果
)  # 导入写完了

__all__ = [  # 声明这个模块对外公开哪些名字
    "TRAIN_MULTI_SEGMENT_SKILL",  # 一项：「TRAIN_MULTI_SEGM…」
    "TrainMultiSegmentPayload",  # 一项：「TrainMultiSegmen…」
    "TrainSubmitResult",  # 一项：「TrainSubmitResul…」
    "build_train_multi_segment_payload",  # 一项：「build_train_mult…」
    "train_score",  # 一项：「train_score」
    "validate_train_submission",  # 一项：「validate_train_s…」
]  # 列表写完了