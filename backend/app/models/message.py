"""
消息模型
"""
import uuid  # uuid：主键在 Python 里生成
from datetime import datetime  # 时间列的类型
from sqlalchemy import String, Text, DateTime, JSON, ForeignKey, func  # 列类型、外键、取数据库当前时间
from sqlalchemy.orm import Mapped, mapped_column, relationship  # 声明列和表之间关联的工具
from sqlalchemy.dialects.postgresql import UUID  # PostgreSQL 的 UUID 类型
from app.models.base import Base  # 所有表模型的基类


class Message(Base):  # 消息表，一条消息一行
    """消息表"""

    id: Mapped[uuid.UUID] = mapped_column(  # 主键列
        UUID(as_uuid=True),  # 数据库里存 UUID，Python 里拿到 UUID 对象
        primary_key=True,  # 这一列是主键
        default=uuid.uuid4  # 在 Python 这边生成
    )  # 主键

    conversation_id: Mapped[uuid.UUID] = mapped_column(  # 属于哪个会话
        UUID(as_uuid=True),  # UUID 类型
        ForeignKey("conversation.id", ondelete="CASCADE"),  # 这里是单数：Conversation 用的是默认表名
        index=True  # 按会话查消息最常用，建索引
    ) # 外键

    # 角色：user, assistant, system
    role: Mapped[str] = mapped_column(String(20), index=True)

    # 消息内容
    content: Mapped[str] = mapped_column(Text)  # Text 不限长度

    # 元数据（JSON 格式）
    extra_info: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(  # 创建时间
        DateTime,  # 带时间的列
        default=func.now(),  # 写入时取数据库当前时间
        index=True  # 拉历史要按时间排，建索引
    )  # 这一列写完了

    # 关系
    conversation: Mapped["Conversation"] = relationship(back_populates="messages")