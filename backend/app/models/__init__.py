"""
数据库模型
"""
from app.models.base import Base  # 基类
from app.models.user import User  # 用户表
from app.models.conversation import Conversation  # 会话表
from app.models.message import Message  # 消息表
from app.models.itinerary_plan import ItineraryPlan  # 行程清单表：要在这里导入，建表时才会建出它

__all__ = ["Base", "User", "Conversation", "Message", "ItineraryPlan"]  # 对外公开这几个名字