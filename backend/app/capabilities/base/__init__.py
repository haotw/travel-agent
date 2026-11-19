

"""
capabilities 公共基座：四类能力共用的缓存与助手函数
"""
from app.capabilities.base.common import (  # 从 app.capabilities.base.common 导入下面这些
    get_agent_and_state,  # get_agent_and_state（拿到这个会话的 Agent）
    duration_to_minutes,  # duration_to_minutes（历时 HH:mm → 分钟（自动代选时按耗时排序用））
    leg_signature,  # leg_signature（一批段 → 一个字符串，当缓存的 key 用）
    legs_with_dates,  # legs_with_dates（按行程顺序算出每一段的 (出发城市, 到达城市,）
)  # 导入写完了
from app.capabilities.base.payload_cache import (  # 从 app.capabilities.base.payload_cache 导入下面这些
    PayloadCache,  # PayloadCache（提交核对用的候选缓存：按 cache_key（会话 id））
    SignatureCache,  # SignatureCache（查询结果缓存：同一个会话、同一批段）
)  # 导入写完了

__all__ = [  # 声明这个模块对外公开哪些名字
    "get_agent_and_state",  # 一项：「get_agent_and_st…」
    "duration_to_minutes",  # 一项：「duration_to_minu…」
    "leg_signature",  # 一项：「leg_signature」
    "legs_with_dates",  # 一项：「legs_with_dates」
    "PayloadCache",  # 一项：「PayloadCache」
    "SignatureCache",  # 一项：「SignatureCache」
]  # 列表写完了