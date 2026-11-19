"""
用户模型
"""
import uuid  # uuid：主键在 Python 里生成
from typing import Optional  # Optional：可以为空的列
from datetime import datetime  # 时间列的类型
from sqlalchemy import String, DateTime, JSON, func  # 列类型，以及 func.now 取数据库当前时间
from sqlalchemy.orm import Mapped, mapped_column, relationship  # 声明列和表之间关联的工具
from sqlalchemy.dialects.postgresql import UUID  # PostgreSQL 的 UUID 类型
from app.models.base import Base  # 所有表模型的基类


class User(Base):  # 用户表
    """用户表"""
    __tablename__ = "users"  # user 是 PostgreSQL 的保留字，所以表名用复数
    id: Mapped[uuid.UUID] = mapped_column(  # 主键列
        UUID(as_uuid=True),  # 数据库里存 UUID，Python 里拿到 UUID 对象
        primary_key=True,  # 这一列是主键
        default=uuid.uuid4  # 主键在 Python 这边生成，写数据库之前就有 id
    )  # 主键写完了

    # ========== 用户名密码登录（H5 / 管理后台用），可以为空 ==========
    # username 列（用户名）：可以为空
    username: Mapped[Optional[str]] = mapped_column(String(50), unique=True, index=True, nullable=True)
    # 邮箱，同样不许重复，也建索引
    email: Mapped[Optional[str]] = mapped_column(String(100), unique=True, index=True, nullable=True)
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # 密码哈希，不存明文

    # 用户偏好（JSON 格式）
    preferences: Mapped[dict] = mapped_column(JSON, default=dict,nullable=True)

    created_at: Mapped[datetime] = mapped_column(  # 创建时间
        DateTime,  # 带时间的列
        default=func.now()  # 写入时取数据库当前时间
    )  # 这一列写完了
    updated_at: Mapped[datetime] = mapped_column(  # 更新时间
        DateTime,  # 带时间的列
        default=func.now(),  # 写入时取当前时间
        onupdate=func.now()  # 每次更新自动刷新
    )  # 这一列写完了

    # 关系
    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="user",  # 对面的 Conversation.user 指回这里
        cascade="all, delete-orphan"  # 删用户时，连带删掉他的会话
    )  # 关联写完了
    # back_populates：两边互相关联
    # back_populates="user" 是告诉 SQLAlchemy：另一个模型里有个叫 user 的属性，它和这里是互相对应的
    '''
    cascade="all, delete-orphan" 是最常用、最严格的级联设置，它包含两个部分：
    all:代表开启所有标准的级联操作,你创建了一个新用户，同时给他创建了一个新对话
    delete-orphan:删除父对象，他对应的Conversations会被自动删除'''  # 多行字符串到这结束