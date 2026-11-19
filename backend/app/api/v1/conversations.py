"""
会话管理 API
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.models.conversation import Conversation  # 会话表
# 入参和出参的结构
from app.schemas.conversation import ConversationCreate, ConversationUpdate, ConversationResponse
from app.services import conversation_service  # 会话相关的逻辑都放在服务层
from app.api.dependencies import get_current_user  # 鉴权依赖

router = APIRouter(prefix="/conversations", tags=["会话管理"])  # 这组接口都挂在 /conversations 下面


@router.post("", response_model=ConversationResponse)  # 新建会话接口
async def create_conversation(  # 新建会话
        data: ConversationCreate,  # 请求体
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """创建新会话"""
    conversation = await conversation_service.create_conversation(db, user.id, data.title)  # 交给服务层去建
    return ConversationResponse.from_orm(conversation)  # 转成出参模型返回


@router.get("", response_model=list[ConversationResponse])  # 列出会话接口
async def list_conversations(  # 列出会话
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """获取用户的所有会话"""
    conversations = await conversation_service.list_conversations(db, user.id)  # 交给服务层去查
    return [ConversationResponse.from_orm(c) for c in conversations]  # 每一条都转成出参模型

@router.get("/{conversation_id}", response_model=ConversationResponse)  # 查单个会话接口
async def get_conversation(  # 查单个会话
        conversation_id: str,  # 路径里的会话 id
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """获取会话详情"""

    result = await db.execute(  # 执行查询
        select(Conversation)  # 查会话表
        .where(Conversation.id == conversation_id)  # 按 id 查
        .where(Conversation.user_id == user.id)  # 只能看自己的会话：别人的一律返回 404
    )  # 查询写完了

    conversation = result.scalar_one_or_none()  # 取一条，没有就是 None

    if not conversation:  # 查不到
        raise HTTPException(  # 都回 404
            status_code=status.HTTP_404_NOT_FOUND,  # 状态码 404
            detail="会话不存在"  # 提示语
        )  # 抛错写完了

    return ConversationResponse.from_orm(conversation)  # 转成出参模型返回


@router.patch("/{conversation_id}", response_model=ConversationResponse)  # 修改会话接口
async def update_conversation(  # 修改会话
        conversation_id: str,  # 路径里的会话 id
        data: ConversationUpdate,  # 请求体
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """更新会话"""

    result = await db.execute(  # 执行查询
        select(Conversation)  # 查会话表
        .where(Conversation.id == conversation_id)  # 按 id 查
        .where(Conversation.user_id == user.id)  # 每条查询都带 user_id
    )  # 查询写完了

    conversation = result.scalar_one_or_none()  # 取一条，没有就是 None

    if not conversation:  # 查不到
        raise HTTPException(  # 都回 404
            status_code=status.HTTP_404_NOT_FOUND,  # 状态码 404
            detail="会话不存在"  # 提示语
        )  # 抛错写完了

    # 更新字段
    if data.title is not None:  # 用 is not None：分清"没传这个字段"和"传了空字符串"
        conversation.title = data.title  # 改标题
    if data.status is not None:  # 传了状态
        conversation.status = data.status  # 改状态

    await db.commit()  # 提交
    await db.refresh(conversation)  # 重新读一遍，拿到新的更新时间

    return ConversationResponse.from_orm(conversation)  # 转成出参模型返回


@router.delete("/{conversation_id}")  # 删除会话接口
async def delete_conversation(  # 删除会话
        conversation_id: str,  # 路径里的会话 id
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """删除会话（软删除）"""

    result = await db.execute(  # 执行查询
        select(Conversation)  # 查会话表
        .where(Conversation.id == conversation_id)  # 按 id 查
        .where(Conversation.user_id == user.id)  # 每条查询都带 user_id
    )  # 查询写完了

    conversation = result.scalar_one_or_none()  # 取一条，没有就是 None

    if not conversation:  # 查不到
        raise HTTPException(  # 都回 404
            status_code=status.HTTP_404_NOT_FOUND,  # 状态码 404
            detail="会话不存在"  # 提示语
        )  # 抛错写完了

    conversation.status = "deleted"  # 软删除：只打个标记，不真删
    await db.commit()  # 提交

    return {"message": "会话已删除"}  # 返回一句话，中间件会再包一层