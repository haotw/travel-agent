"""指标接口：按通道看轮次和耗时（给看板/排查用）

数据来源是消息表：每轮回复的 extra_info.channel 和两条消息的时间差，不需要新表。
scope=all 只在 DEBUG 下开放（本地/测试环境）；生产默认只能看自己的会话。
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status  # 路由、依赖、查询参数
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话

from app.api.dependencies import get_current_user  # 鉴权
from app.config import settings  # DEBUG 开关
from app.models.base import get_db  # 借数据库会话
from app.models.user import User  # 当前用户
from app.services.metrics_report import channel_report  # 聚合

router = APIRouter(prefix="/metrics", tags=["指标"])  # 挂到 /api/v1/metrics


@router.get("/channels")  # GET /api/v1/metrics/channels
async def channel_metrics(  # 按通道统计最近 N 天
    days: int = Query(7, ge=1, le=90, description="最近几天"),  # 时间窗口
    scope: str = Query("me", pattern="^(me|all)$", description="me 只看自己；all 看全部（仅 DEBUG）"),  # 口径
    user: User = Depends(get_current_user),  # 先鉴权
    db: AsyncSession = Depends(get_db),  # 数据库会话
):
    """每个通道的轮次、p50/p95/max、路由降级次数，以及路由/确定性分流的比例"""
    if scope == "all" and not settings.debug:  # 全局数据只在调试环境开放
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="只有 DEBUG 模式可以查看全部用户的指标")  # 拒绝
    return await channel_report(db, None if scope == "all" else user.id, days=days)  # 聚合后返回（外层会包 {code,msg,data}）
