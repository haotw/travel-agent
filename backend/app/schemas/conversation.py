"""
会话相关的 Pydantic 模型
"""
from pydantic import BaseModel  # BaseModel 定结构
from typing import Optional  # Optional：可以不传
from datetime import datetime  # 时间字段的类型
import uuid  # id 字段的类型


class ConversationCreate(BaseModel):  # 新建会话的入参
    """创建会话"""
    title: Optional[str] = "新对话"  # 标题可以不传，默认"新对话"


class ConversationUpdate(BaseModel):  # 修改会话的入参
    """更新会话"""
    title: Optional[str] = None  # 传了才改标题
    status: Optional[str] = None  # 传了才改状态


class ConversationResponse(BaseModel):  # 会话的出参
    """会话响应"""
    id: uuid.UUID  # 会话 id
    user_id: uuid.UUID  # 属于哪个用户
    title: str  # 标题
    status: str  # 状态
    extra_info: dict  # 附加信息
    created_at: datetime  # 创建时间
    updated_at: datetime  # 更新时间

    class Config:  # 这个模型的配置
        from_attributes = True  # 允许直接读 ORM 对象的属性