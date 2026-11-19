"""全国城市接口

GET /api/v1/cities?q=关键词 —— 前端"出发地单选 / 目的地多选"城市选择器数据源。
返回 data: [{name, province}, ...]，q 为空返回全量（前端本地缓存后模糊过滤）。
"""
from fastapi import APIRouter, Query  # 路由，以及声明查询参数

from app.services.city_service import list_cities  # 查城市的函数

router = APIRouter(prefix="/cities", tags=["城市"])  # 这组接口都挂在 /cities 下面


@router.get("")  # 查城市接口
async def get_cities(q: str = Query("", description="模糊匹配城市名/省份，空则返回全量")):  # q 是查询参数，不传就返回全部
    """获取后端内置的全国城市列表。"""
    return list_cities(q)
