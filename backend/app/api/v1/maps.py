"""地图封面图代理：GET /api/v1/maps/static?loc=经度,纬度&sig=签名 → 高德静态地图图片

不需要登录：图片是 <img> 标签直接加载的，发不了 Authorization 头。
防滥用靠签名：只有后端生成清单时签过名的坐标能取图（见 app/services/static_map.py）
"""
from fastapi import APIRouter, HTTPException, Query  # 路由、抛错、查询参数
from fastapi.responses import Response  # Response：直接返回图片字节

from app.services.static_map import fetch_static_map, verify_location  # 校验签名和取图的函数

router = APIRouter(prefix="/maps", tags=["地图"])  # 这组接口都挂在 /maps 下面


@router.get("/static")  # 封面图代理接口，浏览器直接来这里取图
# 坐标和签名都限长，防止乱传
async def static_map(loc: str = Query(..., max_length=32), sig: str = Query(..., max_length=64)):
    """行程清单里没有照片的景点，用这张带标记的小地图当封面"""
    if not verify_location(loc, sig):  # 签名不对
        raise HTTPException(status_code=403, detail="地图地址无效")  # 回 403，别人用不了这个接口
    got = await fetch_static_map(loc)  # 取图
    if got is None:  # 取不到
        raise HTTPException(status_code=502, detail="地图图片暂时取不到")  # 回 502，是上游的问题
    body, ctype = got  # 拆出图片和类型
    # 同一个坐标的图不会变，让浏览器和 CDN 缓存 30 天
    return Response(content=body, media_type=ctype, headers={"Cache-Control": "public, max-age=2592000"})