"""行程清单的地图封面图：浏览器不拿 key 直接请求高德，统一走后端代理

以前没照片的景点，封面图直接写成高德静态地图的地址，地址里带着 Web 服务 key，
存进数据库、发到每个打开清单的浏览器。谁拿到都能用这个 key 调别的接口，消耗的是我们的配额。

现在封面图写成后端地址 /api/v1/maps/static?loc=经度,纬度&sig=签名：
- 签名用服务端密钥算（HMAC），只有后端生成过的坐标能取图，别人没法拿这个接口画任意地图
- 签名不带过期时间：清单存进数据库，几天后再打开也要能看到图
- 同一个坐标的图在后端缓存，反复打开清单不会重复调高德
"""
import hashlib  # hashlib：HMAC 用的摘要算法
import hmac  # hmac：给坐标签名
import re  # re：校验坐标格式
from collections import OrderedDict  # OrderedDict：做容量有限的缓存

import httpx  # httpx：取图片

from app.config import settings  # 密钥和后端地址从配置里拿
from app.services import amap_client  # 高德统一客户端，闸门和重发都在里面

ROUTE_PATH = "/api/v1/maps/static"  # 封面图代理接口的路径
_AMAP_STATIC_URL = "https://restapi.amap.com/v3/staticmap"  # 高德静态地图的地址
_LOC_RE = re.compile(r"^-?\d{1,3}\.\d{6},-?\d{1,2}\.\d{6}$")  # 坐标必须是这个格式，防止乱传

# 最多缓存多少张图（一张约 30~80KB，300 张 20MB 左右）
_CACHE_MAX = 300
_cache: "OrderedDict[str, tuple[bytes, str]]" = OrderedDict()  # 坐标 → 图片的缓存


def _loc(lng: float, lat: float) -> str:  # 坐标固定成 6 位小数，签名才稳定
    """坐标统一成 6 位小数：签名和缓存都按这个字符串算，写法不同的同一个点不会算成两个"""
    return f"{float(lng):.6f},{float(lat):.6f}"  # 格式化成"经度,纬度"


def sign_location(loc: str) -> str:  # 给坐标签名：只有后端生成的地址才能用
    """给一个坐标算签名：密钥是 JWT 密钥加一个用途后缀，只取前 24 位放进地址"""
    key = f"{settings.jwt_secret_key}:static-map".encode()  # 用 JWT 密钥派生一个专用的 key
    return hmac.new(key, loc.encode(), hashlib.sha256).hexdigest()[:24]  # 算 HMAC，取前 24 位就够了


def verify_location(loc: str, sig: str) -> bool:  # 校验地址是不是后端签发的
    """坐标格式对、签名也对得上才放行；比较签名用 compare_digest，不让人按耗时一位一位试"""
    # 格式对，而且签名对；compare_digest 防时序攻击
    return bool(_LOC_RE.match(loc or "")) and hmac.compare_digest(sign_location(loc), sig or "")


def static_map_url(lng: float, lat: float) -> str:  # 生成封面图地址，地址里没有高德 key
    """给前端的封面图地址。PUBLIC_BASE_URL 没配就是相对路径（前后端同域、或者前端把 /api 代理到后端时能用）"""
    loc = _loc(lng, lat)  # 格式化坐标
    # 后端地址 + 路径 + 坐标 + 签名
    return f"{settings.public_base_url.rstrip('/')}{ROUTE_PATH}?loc={loc}&sig={sign_location(loc)}"


async def fetch_static_map(loc: str) -> tuple[bytes, str] | None:  # 取图片，先查缓存
    """取一张带标记的静态地图，先查缓存；取不到返回 None"""
    if loc in _cache:  # 缓存里有
        _cache.move_to_end(loc)  # 挪到最后，算最近用过
        return _cache[loc]  # 交回图片
    async with httpx.AsyncClient(timeout=8) as client:  # 开一个 HTTP 客户端，8 秒超时
        got = await amap_client.get_image(client, "staticmap", _AMAP_STATIC_URL, {  # 过闸门去取图
            # 坐标、缩放、尺寸、标记
            "location": loc, "zoom": 14, "size": "750*400", "markers": f"mid,0xFF6E4E,:{loc}",
        })  # 请求写完了
    if got is not None:  # 取到了
        _cache[loc] = got  # 存进缓存
        while len(_cache) > _CACHE_MAX:  # 超容量
            _cache.popitem(last=False)  # 踢掉最久没用的
    return got  # 交回结果


# ============== 旧数据迁移：清单里存着带 key 的高德静态图地址 ==============
# 预编译正则，存到 _OLD_URL_RE
_OLD_URL_RE = re.compile(r"^https?://restapi\.amap\.com/v3/staticmap\?.*?location=(-?[\d.]+),(-?[\d.]+)")


def rewrite_old_image_url(url: str) -> str:  # 把旧地址换成代理地址，旧地址里带着 key
    """带 key 的高德静态图地址 → 后端代理地址；别的地址原样返回"""
    m = _OLD_URL_RE.match(url or "")  # 按旧地址的格式匹配
    return static_map_url(float(m.group(1)), float(m.group(2))) if m else url  # 匹配到就换，否则原样返回


def rewrite_plan_images(plan_data: dict) -> tuple[dict, int]:  # 把一份清单里的旧地址都换掉，返回改了几个
    """把一份清单（plan_data）里所有旧的静态图地址换掉，返回 (新的清单, 换了几处)"""
    count = 0  # 改了几个
    for day in (plan_data or {}).get("itinerary_list") or []:  # 每一天
        for item in day.get("itinerary") or []:  # 每个时段
            for spot in item.get("scenic_spots_list") or []:  # 每个景点
                old = spot.get("toponym_image") or ""  # 旧地址
                new = rewrite_old_image_url(old)  # 算新地址
                if new != old:  # 有变化
                    spot["toponym_image"] = new  # 写回去
                    count += 1  # 计数
    return plan_data, count  # 交回清单和改动数