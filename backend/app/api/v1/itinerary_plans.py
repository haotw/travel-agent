"""行程清单接口

- GET /api/v1/itinerary-plans/{plan_id} → data 就是 TravelItinerary 的 JSON

是不是这个用户的，在服务层 get_owned_plan 里连会话表核对，所以路径里不需要会话 id；
返回内容由 wrap_json_middleware 包成 {code,msg,data}
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型

from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.api.dependencies import get_current_user  # 鉴权依赖
from app.services.itinerary_plan_service import get_owned_plan  # 查清单并核对归属

router = APIRouter(prefix="/itinerary-plans", tags=["行程清单"])  # 这组接口都挂在 /itinerary-plans 下面


@router.get("/{plan_id}")  # 查一份清单的接口
async def get_itinerary_plan(  # 查清单
        plan_id: str,  # 路径里的清单 id
        user: User = Depends(get_current_user),  # type: ignore
        db: AsyncSession = Depends(get_db),  # 借一个数据库会话
):  # 参数写完了
    """取一份行程清单：data 就是 TravelItinerary 的 JSON（前端按 res.data 显示清单页）"""
    # 是不是这个用户的，在服务层连会话表查（别人猜到 plan_id 也看不了）
    plan = await get_owned_plan(db, plan_id, user.id)
    if not plan:  # 查不到：不存在或是别人的
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="行程清单不存在")  # 都回 404
    return plan.plan_data  # 把清单内容交回去