"""聊天里那几张卡片（高铁、住宿、航班、自驾）的提交接口

- POST /api/v1/skills/train_multi_segment/submit   提交多段高铁的选择
- POST /api/v1/skills/hotel_multi_segment/submit   提交多段住宿的选择
- POST /api/v1/skills/flight_multi_segment/submit  提交多段航班的选择
- POST /api/v1/skills/driving_multi_segment/submit 确认多段自驾路线

每个接口做的事都一样：检查提交的内容 → 写进状态机、往下走一步 → 用 SSE 接着跑下一步。

为什么单独开接口：卡片是"把几段一次选完、一次提交"，走的是单独的 HTTP 请求，不是一条聊天消息。

为什么返回 SSE 而不是 JSON：只改状态不往下跑的话，流程就停住了。卡片发出去时，原来那条 SSE 早就结束了，
前端只会把卡片收起来，没有人去跑住宿那一步（用户选完高铁就没下文了）。
所以提交成功后，拼一句"用户消息"交给 run_chat_turn 接着跑，事件流原样发回前端，
前端用原来的那套处理就能显示住宿、行程这些后续内容
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from fastapi.responses import JSONResponse, StreamingResponse  # 提交成功后用 SSE 接着推
from pydantic import BaseModel, Field, ValidationError  # 请求体的结构
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型

from app.api.dependencies import get_current_user  # 鉴权依赖
from app.api.v1.messages import _SSE_HEADERS, _sse  # SSE 帧的格式和响应头，和发消息的接口用同一套
from app.core.events import ROLE_ASSISTANT, ROLE_DONE, ROLE_ERROR, make_event  # 造事件帧
from app.models.base import get_db  # 借数据库会话
from app.models.message import Message
from app.models.user import User  # 用户表
from app.services.chat_contract_service import (  # 记下卡片已经提交了
    conversation_lock,  # 取会话锁，改状态前要拿
    get_latest_skill_ui_message,
    mark_skill_ui_submitted,  # 记下卡片已提交
    run_chat_turn,  # 接着跑下一轮
)  # 导入写完了
from app.services.conversation_service import get_owned_conversation  # 核对会话归属
from app.capabilities.driving_multi_segment.driving_flow import apply_driving_selection  # 处理自驾提交
from app.capabilities.driving_multi_segment.driving_skill_schema import (  # 自驾卡片的结构
    DRIVING_MULTI_SEGMENT_SKILL,  # 卡片名字
    DrivingSubmitPayload,  # 提交的内容
    DrivingSubmitResult,  # 提交的结果
)  # 导入写完了
from app.capabilities.flight_multi_segment.flight_flow import apply_flight_selection  # 处理航班提交
from app.capabilities.flight_multi_segment.flight_skill_schema import (  # 航班卡片的结构
    FLIGHT_MULTI_SEGMENT_SKILL,  # 卡片名字
    FlightSubmitPayload,  # 提交的内容
    FlightSubmitResult,  # 提交的结果
)  # 导入写完了
from app.capabilities.hotel_multi_segment.hotel_flow import apply_hotel_selection  # 处理住宿提交
from app.capabilities.hotel_multi_segment.hotel_skill_schema import (  # 住宿卡片的结构
    HOTEL_MULTI_SEGMENT_SKILL,  # 卡片名字
    HotelMultiSegmentSubmitPayload,  # 提交的内容
    HotelMultiSegmentSubmitResult,  # 提交的结果
)  # 导入写完了
from app.capabilities.train_multi_segment.train_agent_tool import get_cached_payload
from app.capabilities.train_multi_segment.train_flow import apply_train_selection, requery_train_segment
from app.capabilities.train_multi_segment.train_skill_schema import (  # 高铁卡片的结构
    TRAIN_MULTI_SEGMENT_SKILL,  # 卡片名字
    TrainMultiSegmentPayload,
    TrainSubmitPayload,  # 提交的内容
    TrainSubmitResult,  # 提交的结果
    TrainRequeryRequest,
    TrainRequeryResult,
    TrainSearchCriteria,
)  # 导入写完了
from app.utils.logger import app_logger  # 全项目共用的日志对象

router = APIRouter(prefix="/skills", tags=["Agent Skill"])  # 这组接口都挂在 /skills 下面

class TrainSubmitRequest(BaseModel):  # 高铁提交的请求体
    """高铁卡片提交的内容：会话 id + 卡片上选好的结果"""

    # 会话 id，不能是空的
    conversation_id: str = Field(min_length=1, description="会话 id（= LangGraph thread_id）")
    payload: TrainSubmitPayload = Field(description="前端 onSubmit 抛出的选择结果")  # 用户在卡片上选的内容


class TrainRequeryHttpRequest(BaseModel):
    conversation_id: str = Field(min_length=1)
    segment_id: str = Field(min_length=1)
    candidate_version: int = Field(ge=1)
    criteria: TrainSearchCriteria


class HotelSubmitRequest(BaseModel):  # 住宿提交的请求体
    """住宿卡片提交的内容：会话 id + 卡片上选好的结果"""

    # 会话 id，不能是空的
    conversation_id: str = Field(min_length=1, description="会话 id（= LangGraph thread_id）")
    # 用户在卡片上选的内容
    payload: HotelMultiSegmentSubmitPayload = Field(description="前端 onSubmit 抛出的选择结果")


class FlightSubmitRequest(BaseModel):  # 航班提交的请求体
    """航班卡片提交的内容：会话 id + 卡片上选好的结果"""

    # 会话 id，不能是空的
    conversation_id: str = Field(min_length=1, description="会话 id（= LangGraph thread_id）")
    payload: FlightSubmitPayload = Field(description="前端 onSubmit 抛出的选择结果")  # 用户在卡片上选的内容


class DrivingSubmitRequest(BaseModel):  # 自驾提交的请求体
    """自驾卡片提交的内容：会话 id + 卡片上确认的结果"""

    # 会话 id，不能是空的
    conversation_id: str = Field(min_length=1, description="会话 id（= LangGraph thread_id）")
    payload: DrivingSubmitPayload = Field(description="前端 onSubmit 抛出的确认结果")  # 用户在卡片上确认的内容


def _resume_content(result: TrainSubmitResult) -> str:  # 拼一句话，当成用户说的，让下一轮接着跑
    """接着跑住宿步时拼的那句"用户消息"：告诉模型车次已经定了"""
    legs = "；".join(result.texts) if result.texts else f"{len(result.accepted)} 段车次"  # 每段的文字，没有就只说段数
    return f"我已按卡片选定全部车次：{legs}。请继续为我推荐住宿，并推进后续行程安排。"  # 明确告诉模型下一步做什么


def _hotel_resume_content(result: HotelMultiSegmentSubmitResult) -> str:  # 住宿提交后的那句话
    """接着跑行程步时拼的那句"用户消息"

    餐饮偏好表单上必填，提交住宿时已经写进状态了，所以住宿是最后一项要用户自己选的。
    这句话一定要说"直接生成行程报告"，不能说"请继续为我安排餐饮"：
    模型会顺着去讲餐饮（甚至学着住宿卡片的口气），结果行程一个字都没出来
    """
    stays = "；".join(result.texts) if result.texts else f"{len(result.accepted)} 站住宿"  # 每站的文字，没有就只说站数
    # 住宿是最后一项，请模型直接生成行程
    return f"我已按卡片选定全部住宿：{stays}。住宿是最后一项待确认内容，请直接为我生成完整行程报告。"


def _flight_resume_content(result: FlightSubmitResult) -> str:  # 航班提交后的那句话
    """接着跑住宿步时拼的那句"用户消息"：告诉模型航班已经定了"""
    legs = "；".join(result.texts) if result.texts else f"{len(result.accepted)} 段航班"  # 每段的文字，没有就只说段数
    return f"我已按卡片选定全部航班：{legs}。请继续为我推荐住宿，并推进后续行程安排。"  # 明确告诉模型下一步做什么


def _driving_resume_content(result: DrivingSubmitResult) -> str:  # 自驾提交后的那句话
    """接着跑住宿步时拼的那句"用户消息"：告诉模型自驾路线已经确认了"""
    legs = "；".join(result.texts) if result.texts else f"{len(result.accepted)} 段自驾"  # 每段的文字，没有就只说段数
    return f"我已确认全部自驾路线：{legs}。请继续为我推荐住宿，并推进后续行程安排。"  # 明确告诉模型下一步做什么


def _confirmed_content(label: str, texts: list[str]) -> str:  # 提交成功后先推给用户看的确认文字
    """提交成功后，马上把用户选的内容列出来（代码拼的，每种卡片格式一样）

    用户要求选完以后能在对话里看到自己选了哪趟车、哪家酒店，然后再继续下一步，所以这一条要在接着跑之前发。
    内容是按真实候选查回来的，不是模型写的；没有内容时也至少回一句确认，不能空着
    """
    if not texts:  # 没有文字
        return f"✅ 已确认您选择的{label}。\n"  # 只说确认了
    items = "\n".join(f"{index}. {text}" for index, text in enumerate(texts, 1))  # 每条一行，带序号
    return f"✅ 已确认您选择的{label}：\n{items}\n"  # 拼好返回


def _saved_train_card(message: Message | None) -> TrainMultiSegmentPayload | None:
    if message is None:
        return None
    try:
        return TrainMultiSegmentPayload.model_validate(message.extra_info["skill_ui"]["data"])
    except (KeyError, TypeError, ValidationError):
        return None


async def _save_train_card(
    db: AsyncSession, message: Message | None, saved: TrainMultiSegmentPayload | None,
    payload: TrainMultiSegmentPayload,
) -> None:
    expected = [(s.segment_id, s.from_, s.to, s.date) for s in payload.segments]
    if message is None or saved is None or expected != [
        (s.segment_id, s.from_, s.to, s.date) for s in saved.segments
    ]:
        raise HTTPException(status_code=409, detail="当前行程已变化，请使用最新高铁卡片")
    extra = message.extra_info
    data = payload.model_dump(mode="json", by_alias=True)
    frame = {**extra["skill_ui"], "data": data}
    if frame != extra["skill_ui"]:
        message.extra_info = {**extra, "skill_ui": frame}
        await db.commit()

@router.post("/train_multi_segment/submit")  # 高铁卡片的提交接口
async def submit_train_multi_segment(  # 提交高铁选择
        req: TrainSubmitRequest,  # 请求体，FastAPI 自动校验
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """提交多段高铁：检查内容（不检查换乘时间）→ 写进状态机 → 接着跑住宿步"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)  # 先核对会话归属，开流之前就要查完
    if not conv:  # 查不到
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    async with conversation_lock(req.conversation_id):
        message = await get_latest_skill_ui_message(db, conv.id, TRAIN_MULTI_SEGMENT_SKILL)
        saved = _saved_train_card(message)
        result = await apply_train_selection(req.conversation_id, req.payload, saved)
        if not result.ok:
            if result.code == "STALE_CANDIDATE":
                current = get_cached_payload(req.conversation_id)
                if message is not None and saved is not None and current is not None:
                    await _save_train_card(db, message, saved, current)
                return JSONResponse(status_code=409, content=result.model_dump(mode="json", by_alias=True))
            return JSONResponse(status_code=400, content=result.model_dump(mode="json", by_alias=True))
        await mark_skill_ui_submitted(db, conv.id, TRAIN_MULTI_SEGMENT_SKILL, req.payload)

    async def event_generator():
        # HTTP 200 表示车次已写入状态。后续 SSE 负责住宿规划。
        app_logger.info(f"🚄 卡片提交成功，SSE 续跑后续步骤：已确认 {len(result.texts)} 段")
        # 3. 先在对话里把用户选的车次列出来，用户能看到自己选了什么
        yield _sse(make_event(ROLE_ASSISTANT, _confirmed_content("车次（按行程段顺序）", result.texts)))
        # 4. 接着跑下一步：拼一句"用户消息"，加上下面三个参数，走和普通发消息一样的流程
        stream = await run_chat_turn(
            db, str(user.id), req.conversation_id, _resume_content(result),  # 当成用户说了一句话，接着跑
            force_planning=True,  # 这一轮一定要接着跑规划，所以直接指定走状态机，不让意图判断去猜
            persist_user=False,   # 这句"用户消息"是代码拼的，不存进聊天记录：用户没打过这句话
            resume_stage="accommodation_planning",  # 开头那句话：车次已确认，正在规划住宿
        )  # 调用写完了
        async for event in stream:  # 续跑的帧一帧帧读
            yield _sse(event)  # 写成 SSE 格式发出去

    return StreamingResponse(  # 包成流式响应返回
        event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS  # 响应类型和防缓冲的头
    )  # 响应写完了


@router.post("/train_multi_segment/requery", response_model=TrainRequeryResult)
async def requery_train_multi_segment(
        req: TrainRequeryHttpRequest,
        user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
) -> TrainRequeryResult:
    """只重新查询一段；会话归属、当前步骤、段、站点和候选版本均由后端校验。"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    request = TrainRequeryRequest(segment_id=req.segment_id, candidate_version=req.candidate_version,
                                  criteria=req.criteria)
    async with conversation_lock(req.conversation_id):
        message = await get_latest_skill_ui_message(db, conv.id, TRAIN_MULTI_SEGMENT_SKILL)
        saved = _saved_train_card(message)

        async def save_card(payload: TrainMultiSegmentPayload) -> None:
            await _save_train_card(db, message, saved, payload)

        result = await requery_train_segment(req.conversation_id, request, saved, save_card=save_card)
        if result.code == "STALE_CANDIDATE":
            current = get_cached_payload(req.conversation_id)
            if message is not None and saved is not None and current is not None:
                await save_card(current)
        return result


@router.post("/hotel_multi_segment/submit")  # 住宿卡片的提交接口
async def submit_hotel_multi_segment(  # 提交住宿选择
        req: HotelSubmitRequest,  # 请求体，FastAPI 自动校验
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """提交多段住宿：检查内容（不检查日期）→ 写进状态机 → 接着跑行程步"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)  # 先核对会话归属，开流之前就要查完
    if not conv:  # 查不到
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    async def event_generator():  # 生成器：提交和续跑的帧都从这里推出去
        async with conversation_lock(req.conversation_id):   # 等这个会话正在跑的那一轮跑完，再改状态
            result = await apply_hotel_selection(req.conversation_id, req.payload)  # 核对并写状态
        if not result.ok:  # 提交不合法
            # 提交的内容不对：在流里说一声（前端显示成一条回复，卡片还开着，用户可以重选）
            yield _sse(make_event(ROLE_ERROR, result.msg))
            yield _sse(make_event(ROLE_DONE, "finish", code=400))  # 推结束帧，状态码 400
            return  # 到这就结束
        # 把"已提交、选了什么"记到卡片所在的消息里，切走再回来卡片还是已提交的样子
        await mark_skill_ui_submitted(db, conv.id, HOTEL_MULTI_SEGMENT_SKILL, req.payload)
        # 记一条
        app_logger.info(f"🏨 住宿卡片提交成功，SSE 续跑后续步骤：已确认 {len(result.texts)} 站")
        # 先在对话里把用户选的住宿列出来（门店或品牌，按站的顺序），再接着跑下一步
        yield _sse(make_event(ROLE_ASSISTANT, _confirmed_content("住宿（按行程站顺序）", result.texts)))
        stream = await run_chat_turn(  # 提交成功，接着跑
            db, str(user.id), req.conversation_id, _hotel_resume_content(result),  # 当成用户说了一句话
            force_planning=True,  # 这一轮一定要接着跑规划，所以直接指定走状态机，不让意图判断去猜
            persist_user=False,   # 这句"用户消息"是代码拼的，不存进聊天记录：用户没打过这句话
            # 开头那句话按状态机实际走到的那一步来写（住宿已确认，正在生成行程报告）
            resume_stage=result.next_step or None,
        )  # 调用写完了
        async for event in stream:  # 续跑的帧一帧帧读
            yield _sse(event)  # 写成 SSE 格式发出去

    return StreamingResponse(  # 包成流式响应返回
        event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS  # 响应类型和防缓冲的头
    )  # 响应写完了


@router.post("/flight_multi_segment/submit")  # 航班卡片的提交接口
async def submit_flight_multi_segment(  # 提交航班选择
        req: FlightSubmitRequest,  # 请求体，FastAPI 自动校验
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """提交多段航班：检查内容（不检查航班时间）→ 写进状态机 → 接着跑住宿步"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)  # 先核对会话归属，开流之前就要查完
    if not conv:  # 查不到
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    async def event_generator():  # 生成器：提交和续跑的帧都从这里推出去
        async with conversation_lock(req.conversation_id):   # 等这个会话正在跑的那一轮跑完，再改状态
            result = await apply_flight_selection(req.conversation_id, req.payload)  # 核对并写状态
        if not result.ok:  # 提交不合法
            # 提交的内容不对：在流里说一声（前端显示成一条回复，卡片还开着，用户可以重选）
            yield _sse(make_event(ROLE_ERROR, result.msg))
            yield _sse(make_event(ROLE_DONE, "finish", code=400))  # 推结束帧，状态码 400
            return  # 到这就结束
        # 把"已提交、选了什么"记到卡片所在的消息里，切走再回来卡片还是已提交的样子
        await mark_skill_ui_submitted(db, conv.id, FLIGHT_MULTI_SEGMENT_SKILL, req.payload)
        # 记一条
        app_logger.info(f"✈️ 航班卡片提交成功，SSE 续跑后续步骤：已确认 {len(result.texts)} 段")
        # 先在对话里把用户选的航班列出来（按段的顺序），再接着跑下一步
        yield _sse(make_event(ROLE_ASSISTANT, _confirmed_content("航班（按行程段顺序）", result.texts)))
        stream = await run_chat_turn(  # 提交成功，接着跑
            db, str(user.id), req.conversation_id, _flight_resume_content(result),  # 当成用户说了一句话
            force_planning=True,  # 这一轮一定要接着跑规划，所以直接指定走状态机，不让意图判断去猜
            persist_user=False,   # 这句"用户消息"是代码拼的，不存进聊天记录：用户没打过这句话
            resume_stage="accommodation_planning",  # 开头那句话：航班已确认，正在规划住宿
        )  # 调用写完了
        async for event in stream:  # 续跑的帧一帧帧读
            yield _sse(event)  # 写成 SSE 格式发出去

    return StreamingResponse(  # 包成流式响应返回
        event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS  # 响应类型和防缓冲的头
    )  # 响应写完了


@router.post("/driving_multi_segment/submit")  # 自驾卡片的提交接口
async def submit_driving_multi_segment(  # 提交自驾确认
        req: DrivingSubmitRequest,  # 请求体，FastAPI 自动校验
        user: User = Depends(get_current_user),  # 要登录
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """确认多段自驾：检查内容（不检查时间和路线）→ 写进状态机 → 接着跑住宿步"""
    conv = await get_owned_conversation(db, req.conversation_id, user.id)  # 先核对会话归属，开流之前就要查完
    if not conv:  # 查不到
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")  # 一律回 404

    async def event_generator():  # 生成器：提交和续跑的帧都从这里推出去
        async with conversation_lock(req.conversation_id):   # 等这个会话正在跑的那一轮跑完，再改状态
            result = await apply_driving_selection(req.conversation_id, req.payload)  # 核对并写状态
        if not result.ok:  # 提交不合法
            # 提交的内容不对：在流里说一声（前端显示成一条回复，卡片还开着，用户可以重试）
            yield _sse(make_event(ROLE_ERROR, result.msg))
            yield _sse(make_event(ROLE_DONE, "finish", code=400))  # 推结束帧，状态码 400
            return  # 到这就结束
        # 把"已提交、选了什么"记到卡片所在的消息里，切走再回来卡片还是已提交的样子
        await mark_skill_ui_submitted(db, conv.id, DRIVING_MULTI_SEGMENT_SKILL, req.payload)
        # 记一条
        app_logger.info(f"🚗 自驾卡片提交成功，SSE 续跑后续步骤：已确认 {len(result.texts)} 段")
        # 先在对话里把用户确认的自驾路线列出来（按段的顺序），再接着跑下一步
        yield _sse(make_event(ROLE_ASSISTANT, _confirmed_content("自驾路线（按行程段顺序）", result.texts)))
        stream = await run_chat_turn(  # 提交成功，接着跑
            db, str(user.id), req.conversation_id, _driving_resume_content(result),  # 当成用户说了一句话
            force_planning=True,  # 这一轮一定要接着跑规划，所以直接指定走状态机，不让意图判断去猜
            persist_user=False,   # 这句"用户消息"是代码拼的，不存进聊天记录：用户没打过这句话
            resume_stage="accommodation_planning",  # 开头那句话：自驾已确认，正在规划住宿
        )  # 调用写完了
        async for event in stream:  # 续跑的帧一帧帧读
            yield _sse(event)  # 写成 SSE 格式发出去

    return StreamingResponse(  # 包成流式响应返回
        event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS  # 响应类型和防缓冲的头
    )  # 响应写完了
