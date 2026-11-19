"""
会话模型
"""
import uuid  # uuid：主键在 Python 里生成
from datetime import datetime  # 时间列的类型
from sqlalchemy import String, DateTime, JSON, ForeignKey, func  # 列类型、外键、取数据库当前时间
from sqlalchemy.orm import Mapped, mapped_column, relationship  # 声明列和表之间关联的工具
from sqlalchemy.dialects.postgresql import UUID  # PostgreSQL 的 UUID 类型
from app.models.base import Base  # 所有表模型的基类


class Conversation(Base):  # 会话表，没写 __tablename__，表名就是 conversation
    """会话表"""

    id: Mapped[uuid.UUID] = mapped_column(  # 主键列
        UUID(as_uuid=True),  # 数据库里存 UUID，Python 里拿到 UUID 对象
        primary_key=True,  # 这一列是主键
        default=uuid.uuid4  # 在 Python 这边生成
    ) # 主键

    user_id: Mapped[uuid.UUID] = mapped_column(  # 这个会话属于哪个用户
        UUID(as_uuid=True),  # UUID 类型
        ForeignKey("users.id", ondelete="CASCADE"),  # 外键指向 users 表（复数）
        index=True  # 按用户查会话最常用，建索引
    ) # 外键

    title: Mapped[str] = mapped_column(String(200), default="新对话")  # 标题，默认"新对话"，第一句话发来时会改

    # 状态：active, archived, deleted
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)  # 软删除只改这一列

    # 元数据（JSON 格式）
    extra_info: Mapped[dict] = mapped_column(JSON, default=dict)

    # 创建时间，带时区
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=func.now())

    # 更新时间，每次更新自动刷新
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=func.now(), onupdate=func.now())

    # 关系
    user: Mapped["User"] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(  # 这个会话的消息
        back_populates="conversation",  # 对面的 Message.conversation 指回这里
        cascade="all, delete-orphan",  # 删会话时，连带删掉消息
        order_by="Message.created_at"  # 写成字符串，用到时才去找 Message 类；访问 conv.messages 会自动按时间排好
    )  # 关联写完了