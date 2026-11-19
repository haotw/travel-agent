"""消息接口：发消息、拉历史消息

路径直接挂在 /api/v1/messages 下面（不写成 conversations/{id}/messages 那种嵌套）：
- POST /api/v1/messages  请求体 {conversation_id, content} → 返回 SSE 流
- GET  /api/v1/messages?conversation_id=xxx → {conversation, messages}

普通响应由 wrap_json_middleware 包成 {code,msg,data}；SSE 是 text/event-stream，不会被包
"""
import json  # json：把一帧事件转成字符串
from fastapi import APIRouter, Depends, HTTPException, status, Query  # FastAPI 的路由、依赖注入和查询参数
from fastapi.responses import StreamingResponse  # StreamingResponse 边生成边发，SSE 靠它
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句

from app.models.base import get_db  # get_db：一个请求借一个数据库会话
from app.models.user import User  # 当前用户的表模型，给类型提示用
from app.models.message import Message  # 消息表，拉历史时查它
from app.schemas.message import MessageSendRequest  # 发消息的请求体结构
from app.api.dependencies import get_current_user  # get_current_user：验令牌，拿到当前用户
from app.services.chat_contract_service import run_chat_turn  # run_chat_turn：一轮对话的总调度
from app.services.conversation_service import get_owned_conversation  # 查会话并核对归属

router = APIRouter(prefix="/messages", tags=["消息"])  # 这组接口都挂在 /messages 下面

# SSE 的响应头：把各层缓冲都关掉，保证一个字一个字地推
_SSE_HEADERS = {
    "Cache-Control": "no-cache",  # 不许浏览器和代理缓存，SSE 要实时
    "Connection": "keep-alive",  # 连接保持住，不要发完一帧就断
    "X-Accel-Buffering": "no",  # 关掉 Nginx 的缓冲（本地好好的，一放到 Nginx 后面就变成一卡一卡地出字）
}  # SSE 响应头写完了


def _sse(event: dict) -> str:  # 把一帧事件写成 SSE 格式
    """一条事件 → 一帧 SSE（去掉值是 None 的字段）"""
    # 值是 None 的字段去掉：大部分帧的 code 都是 None，没必要给前端发 "code": null
    frame = {k: v for k, v in event.items() if v is not None}
    # 一帧 SSE = "data: " + JSON + 两个换行；少一个换行，前端会一直等
    return f"data: {json.dumps(frame, ensure_ascii=False)}\n\n"

@router.post("")  # POST /messages：发一句话，回复用 SSE 推回来
async def send_message(  # 发消息接口
        req: MessageSendRequest,  # 请求体，FastAPI 自动校验
        user: User = Depends(get_current_user),  # 先过鉴权，拿到当前用户；令牌不对直接 401
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """发消息：JWT 放在标准的 Authorization 头里（前端用 fetch，不是原生 EventSource），返回 SSE 流"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)  # 先核对会话归属，开流之前就要查完
    if not conv:  # 查不到：不存在或者是别人的
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    async def event_generator():  # 生成器函数：StreamingResponse 一边调它一边往外发
        # run_chat_turn 马上返回事件流（活在后台跑），这里马上就能开始读
        stream = await run_chat_turn(db, str(user.id), req.conversation_id, req.content,
                                     form=req.form.model_dump() if req.form else None)  # 有表单就转成字典传下去，没有就传 None
        async for event in stream:  # 事件流推来一帧就处理一帧
            # 每 yield 一帧，StreamingResponse 就马上写给浏览器
            yield _sse(event)

    return StreamingResponse(  # 把生成器包成流式响应返回
        event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS  # 响应类型必须是 text/event-stream，再带上防缓冲的头
    )  # 响应写完了

@router.get("")  # GET /messages：拉这个会话的历史消息
async def list_messages(  # 拉历史消息接口
        conversation_id: str = Query(..., min_length=1, description="会话 id"),  # 会话 id 放在查询参数里，不能为空
        user: User = Depends(get_current_user),  # 同样要先验令牌
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """拉历史消息：{conversation, messages}（回复的全文、行程清单、卡片都存在 message.extra_info 里）"""
    conv = await get_owned_conversation(db, conversation_id, user.id)  # 同样要核对归属，别人的历史不能看
    if not conv:  # 查不到
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    result = await db.execute(  # 查这个会话的消息
        select(Message)  # 查消息表
        .where(Message.conversation_id == conv.id)  # 只查这个会话的
        .order_by(Message.created_at)  # 按创建时间正序，聊天记录从旧到新
    )  # 查询写完了
    messages = result.scalars().all()  # 取出全部消息对象
    return {"conversation": conv.to_dict(), "messages": [m.to_dict() for m in messages]}  # 会话信息和消息都转成字典返回，中间件会再包一层