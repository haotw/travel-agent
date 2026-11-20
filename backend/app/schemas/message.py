"""
消息相关的 Pydantic 模型
"""
from typing import Optional  # Optional：这个字段可以不传

from pydantic import BaseModel, Field, model_validator  # BaseModel 校验请求体；Field 配校验规则


class CityStay(BaseModel):
    """用户指定的一站停留天数。days 是该城市占用的行程日数，不是酒店晚数。"""

    city: str = Field(..., min_length=1)
    days: int = Field(..., ge=1)


class TripForm(BaseModel):  # 前端规划表单的结构，有了它就不用再问模型提需求
    """前端规划表单的结构化字段，和 content 里那段文字是同一份内容

    带上它，后端直接用这里的值记需求（状态机）、组需求（快速通道），不再让模型从文字里读，也不用代码去解析文字。
    取值和 UserRequirement 一致：交通 train/flight/driving，餐饮 specialty/chain/local，
    住宿 comfort_hotel/star_hotel/economy_hotel/hostel/youth_hostel（空列表表示不限），风格 relaxation/culture/adventure/food
    """
    departure_city: str = Field(..., min_length=1)  # 出发地必填，至少 1 个字
    departure_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")  # 日期必填，正则卡死 YYYY-MM-DD 格式
    travel_days: int = Field(..., ge=1)  # 天数必填，至少 1 天
    destination: str = ""                       # 多个城市用顿号隔开；空 = 让 AI 推荐
    adult_count: int = Field(default=1, ge=1)  # 成人至少 1 位
    children_count: int = Field(default=0, ge=0)  # 儿童可以是 0
    budget_min: float = Field(default=0, ge=0)  # 人均，元
    budget_max: float = Field(default=0, ge=0)  # 预算上限，0 表示没填
    transport_types: list[str] = Field(default_factory=list)  # 勾选的交通方式
    travel_styles: list[str] = Field(default_factory=list)  # 旅行风格
    food_preferences: list[str] = Field(default_factory=list)  # 饮食偏好
    accommodation_types: list[str] = Field(default_factory=list)  # 住宿类型
    special_needs: str = ""  # 特殊需求，用户自由填写
    auto_confirm: bool = False                  # 勾了"全程交给 AI 自动确认"
    # 可选：用户自己给每个目的地分配几天；空列表表示继续使用后端的平均分配规则
    city_stays: list[CityStay] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_city_stays(self):
        """自定义分配必须覆盖全部目的地、保持路线顺序，并且总和等于旅行天数。"""
        if not self.city_stays:
            return self
        from app.core.trip_schedule import ordered_play_cities

        expected = ordered_play_cities(self.departure_city, self.destination)
        actual = [stay.city.strip() for stay in self.city_stays]
        if actual != expected:
            raise ValueError(f"city_stays 必须按目的地顺序完整填写：{'、'.join(expected) or '无目的地'}")
        total = sum(stay.days for stay in self.city_stays)
        if total != self.travel_days:
            raise ValueError(f"city_stays 天数合计必须等于 travel_days（当前 {total} != {self.travel_days}）")
        return self


class MessageSendRequest(BaseModel):  # 发消息接口的请求体
    """发消息的请求体：会话 id 放在 body 里（路径就是 /api/v1/messages）"""
    conversation_id: str = Field(..., min_length=1)  # 这里只检查不是空的，UUID 格式对不对交给后面去判断
    content: str = Field(..., min_length=1)  # 消息内容不能是空的
    # 提交规划表单时带上；普通聊天不带。不带时后端照旧由模型读 content
    form: Optional[TripForm] = None
