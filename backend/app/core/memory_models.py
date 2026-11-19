"""
长期记忆数据模型
使用 Pydantic BaseModel 定义结构化的用户记忆数据
"""
from typing import Optional  # Optional：更新时间这类字段一开始可能没有
from pydantic import BaseModel, Field  # BaseModel 定义结构；Field 配默认值和说明


# ============== 用户画像模型 ==============

class UserProfile(BaseModel):  # 用户画像：偏好类的信息，跨会话都用得上
    """
    用户画像
    存储用户的基础偏好和个人信息
    """
    # 旅行风格偏好(可多选)
    travel_styles: list[str] = Field(
        default_factory=list,  # 默认空列表，用 default_factory 每次新建一个，不共用
        description="旅行风格偏好，如：休闲度假、文化探索、户外冒险、美食之旅"  # 字段说明，文档和模型都看它
    )  # Field 写完了

    # 饮食禁忌/过敏
    dietary_restrictions: list[str] = Field(
        default_factory=list,  # 默认空列表
        description="饮食禁忌，如：素食、清真、无麸质、海鲜过敏、花生过敏、乳糖不耐受"  # 字段说明：饮食禁忌，推荐餐厅时要避开
    )  # Field 写完了

    # 饮食偏好
    food_preferences: list[str] = Field(
        default_factory=list,  # 默认空列表
        description="饮食偏好，如：辣、甜、酸、清淡、重口味、当地特色、火锅、烧烤"  # 字段说明：口味偏好
    )  # Field 写完了

    # 更新时间
    updated_at: Optional[str] = Field(
        default=None,  # 默认没有时间
        description="最后更新时间"  # 字段说明
    )  # Field 写完了


# ============== 出行历史模型 ==============

class TravelRecord(BaseModel):  # 一次完成的旅行记录
    """
    单次旅行记录
    """
    destination: str = Field(..., description="目的地")  # 目的地，... 表示必填
    start_date: str = Field(..., description="开始日期，格式：YYYY-MM-DD")  # 开始日期，必填
    end_date: str = Field(..., description="结束日期，格式：YYYY-MM-DD")  # 结束日期，必填；少填就校验不过
    visited_attractions: list[str] = Field(  # 这次去过的景点
        default_factory=list,  # 默认空列表
        description="游玩过的景点列表"  # 字段说明
    )  # Field 写完了


class AccommodationPreference(BaseModel):  # 住宿偏好：单独放一个模型，改起来不影响别的
    """
    住宿偏好
    """
    preferred_types: list[str] = Field(  # 喜欢的住宿类型
        default_factory=list,  # 默认空列表
        description="偏好的住宿类型，如：星级酒店、经济酒店、特色民宿、青年旅社"  # 字段说明
    )  # Field 写完了
    avg_budget_per_night: Optional[float] = Field(  # 每晚预算，可以不填
        default=None,  # 默认没有
        description="平均每晚预算（单位：元）"  # 字段说明
    )  # Field 写完了


class TravelHistory(BaseModel):  # 出行历史：和画像分开存，各改各的
    """
    出行历史
    存储用户的历史旅行记录和住宿偏好
    """
    # 已完成的旅行记录
    completed_trips: list[TravelRecord] = Field(
        default_factory=list,  # 默认空列表
        description="已完成的旅行记录列表"  # 字段说明
    )  # Field 写完了

    # 去过的景点(汇总,用于避免重复推荐)
    visited_attractions: list[str] = Field(
        default_factory=list,  # 默认空列表
        description="所有去过的景点汇总，用于避免重复推荐"  # 字段说明：推荐时避开去过的
    )  # Field 写完了

    # 住宿偏好
    accommodation_preference: AccommodationPreference = Field(
        default_factory=AccommodationPreference,  # 默认新建一份空的住宿偏好
        description="用户的住宿偏好设置"  # 字段说明
    )  # Field 写完了

    # 更新时间
    updated_at: Optional[str] = Field(
        default=None,  # 默认没有时间
        description="最后更新时间"  # 字段说明
    )  # Field 写完了


# ============== 完整用户记忆模型 ==============

class UserMemory(BaseModel):  # 一个用户的全部长期记忆，拼提示词时用
    """
    用户完整长期记忆
    整合用户画像和出行历史
    """
    user_id: str = Field(..., description="用户唯一标识ID")  # 属于哪个用户，必填

    profile: UserProfile = Field(  # 画像部分
        default_factory=UserProfile,  # 默认一份空画像
        description="用户画像信息"  # 字段说明
    )  # Field 写完了

    history: TravelHistory = Field(  # 历史部分
        default_factory=TravelHistory,  # 默认一份空历史
        description="用户出行历史记录"  # 字段说明
    )  # Field 写完了