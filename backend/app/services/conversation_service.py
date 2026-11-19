"""会话相关的业务逻辑：/api/v1/conversations 接口和对话服务都用这里，只有这一份实现"""
import uuid  # uuid：把字符串转成 UUID
from uuid import UUID  # UUID 类型，给类型提示用
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句

from app.models.conversation import Conversation  # 会话表


# 新建会话
async def create_conversation(db: AsyncSession, user_id: UUID, title: str = "新对话") -> Conversation:
    """新建一个会话，存进数据库"""
    conv = Conversation(user_id=user_id, title=title, status="active")  # 建会话对象，状态是 active
    db.add(conv)  # 放进会话，还没写库
    await db.commit()  # 提交，真正写库
    await db.refresh(conv)  # 重新读一遍，拿到数据库生成的时间
    return conv  # 交回新会话


async def list_conversations(db: AsyncSession, user_id: UUID) -> list[Conversation]:  # 列出这个用户的会话
    """这个用户的会话列表：去掉软删除的，按更新时间从新到旧"""
    result = await db.execute(  # 执行查询
        select(Conversation)  # 查会话表
        .where(Conversation.user_id == user_id)  # 只查这个用户的
        .where(Conversation.status != "deleted")  # 软删的不显示
        .order_by(Conversation.updated_at.desc())  # 最近更新的排前面
    )  # 查询写完了
    return list(result.scalars().all())  # 取出全部结果，转成列表


# 按 id 查会话，同时核对是不是这个用户的
async def get_owned_conversation(db: AsyncSession, session_id: str, user_id: UUID) -> Conversation | None:
    """按前端传的会话 id（字符串）查这个用户的会话；id 格式不对或者不存在都返回 None"""
    try:  # 前端传的 id 可能格式不对
        conv_id = uuid.UUID(session_id)  # 转成 UUID
    except ValueError:  # 格式不对
        return None  # 直接当查不到，不让乱写的 id 走到数据库
    result = await db.execute(  # 执行查询
        select(Conversation).where(  # 查会话表
            Conversation.id == conv_id, Conversation.user_id == user_id  # 防止看到别人的会话：会话 id 对了，还要是这个用户的
        )  # 条件写完了
    )  # 查询写完了
    return result.scalar_one_or_none()  # 取一条，没有就是 None