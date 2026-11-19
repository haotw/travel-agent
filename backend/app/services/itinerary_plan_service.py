"""行程清单：把行程整理成前端"行程清单"页面要的结构，补上景点坐标、图片和路线，存进数据库"""
import asyncio  # asyncio：补坐标时并发查
import re  # re：清理地名
import uuid  # uuid：生成清单 id
import httpx  # httpx：调高德
from sqlalchemy import select  # select 拼查询语句
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from pydantic import BaseModel, Field  # BaseModel 定清单的结构
from sqlalchemy.orm import Mapped  # 返回类型标注用

from app.config import settings  # key 从配置里拿
from app.data.cities import CITY_PROVINCE  # 全国城市表，判断是不是城市
from app.services import amap_client  # 高德统一客户端
from app.services.static_map import static_map_url  # 生成封面图地址
from app.models.itinerary_plan import ItineraryPlan  # 清单表
from app.models.conversation import Conversation  # 查清单时顺便核对是不是这个用户的
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.services.quality_check_service import schedule_quality_check  # 存完以后在后台打个分


# 按清单 id 和会话 id 查一份清单
async def get_plan(db: AsyncSession, plan_id: str, conversation_id: uuid.UUID) -> ItineraryPlan | None:
    """按清单 id 和会话 id 查一份行程清单"""
    result = await db.execute(  # 执行查询
        select(ItineraryPlan).where(  # 查清单表
            ItineraryPlan.plan_id == plan_id,  # 清单 id
            ItineraryPlan.conversation_id == conversation_id,  # 还要是这个会话的
        )  # 条件写完了
    )  # 查询写完了
    return result.scalar_one_or_none()  # 取一条，没有就是 None


# 按清单 id 查，同时核对是不是这个用户的
async def get_owned_plan(db: AsyncSession, plan_id: str, user_id: uuid.UUID) -> ItineraryPlan | None:
    """按清单 id 查行程清单，并核对是不是这个用户的

    接口路径 /api/v1/itinerary-plans/{plan_id} 里没有会话 id，所以连会话表核对用户，防止拿别人的清单 id 来看
    """
    result = await db.execute(  # 执行查询
        select(ItineraryPlan)  # 查清单表
        # 清单表里没有 user_id，顺着"清单 → 会话 → 用户"连表查，一条 SQL 既查到了、也挡住了别人的清单
        .join(Conversation, Conversation.id == ItineraryPlan.conversation_id)
        .where(ItineraryPlan.plan_id == plan_id, Conversation.user_id == user_id)  # 清单 id 对，而且会话属于这个用户
    )  # 查询写完了
    return result.scalar_one_or_none()  # 取一条，没有就是 None

# ============== 前端行程清单页面要的数据结构（字段名和前端一模一样，不能改） ==============

class ScenicSpot(BaseModel):  # 清单里的一个条目
    """景点"""
    toponym: str = Field(description="景点名称")  # 名字
    toponym_desc: str = Field(description="景点介绍，50-100字")  # 介绍
    toponym_image: str = Field(description="封面图 URL，无则空字符串")  # 封面图地址
    toponym_image_list: list[str] = Field(description="图片列表，无则空数组")  # 图片列表
    longitude: float | None = Field(default=None, description="经度")  # 经度，后面补
    latitude: float | None = Field(default=None, description="纬度")  # 纬度，后面补
    city: str = Field(default="", description="活动实际发生城市")
    activity_type: str = Field(default="attraction", description="活动类型")
    start_time: str = ""
    end_time: str = ""


class ItineraryItem(BaseModel):  # 一个时段
    """时段安排"""
    time: str = Field(description="时段，如：上午/下午/晚上")  # 上午、中午、下午、晚上
    scenic_spots_list: list[ScenicSpot]  # 这个时段的条目


class ItineraryDay(BaseModel):  # 一天
    """一天"""
    id: str = Field(description="唯一标识，随机字符串")  # 唯一标识
    day: str = Field(description="第几天，如：第一天")  # 第几天
    itinerary: list[ItineraryItem]  # 这天的时段
    route_polylines: list[list[float]] = Field(default_factory=list)  # 每段驾车路线的坐标，排成 [纬度,经度,纬度,经度,...]（高德接口给的）


# 四层嵌套正好对着前端组件的四层；字段名和前端代码一字不差，改一个前端就显示不出来
class TravelItinerary(BaseModel):
    """行程清单（前端行程清单页面用的数据）"""
    title: str = Field(description="行程标题")  # 清单标题
    itinerary_list: list[ItineraryDay]  # 每天的内容

# 清单里的时段和顺序，和行程正文一样
_SLOT_TIME_LABELS = (
    ("morning", "上午"), ("noon", "中午"), ("afternoon", "下午"), ("evening", "晚上"),  # 四个时段的英文键和中文名
)  # 元组写完了


# 认条目开头的时间，提名字时要去掉
_LEAD_TIME_RE = re.compile(r"^\s*\d{1,2}[:：]\d{2}(\s*[-~—]\s*\d{1,2}[:：]\d{2})?\s*(前后|左右)?\s*")

# 行程提示词要求模型把要去的地方、店名写在「」里（「南市食品街」「狗不理」），清单就拿它当标题、去高德搜
_PLACE_MARK_RE = re.compile(r"「([^「」]{1,24})」")


def _spot_from_text(value) -> ScenicSpot:  # 把一条行程活动转成清单条目
    """代码拼清单时，把一条行程文字变成一个景点：开头那一截当景点名，整条当介绍（图片、坐标后面再补）

    一定要先去掉开头的时间：按冒号切的话，"09:00 天安门广场观升旗"会被切成"09"，
    后面拿"09"去高德搜坐标和图片，整份清单就既没坐标也没图了
    """
    activity = value if isinstance(value, dict) else {}
    if activity:
        start, end = str(activity.get("start_time") or ""), str(activity.get("end_time") or "")
        clock = f"{start}-{end}" if start and end and start != end else start
        title = str(activity.get("title") or "").strip()
        content = str(activity.get("content") or title).strip()
        text = " ".join(x for x in (clock, content) if x).strip()
    else:
        text, title = str(value).strip(), ""
    # 写了「地名」就用它；没写的（退房、自由安排、车次）照旧取开头那一截。
    # 以前只取开头，"13:40 南市食品街吃耳朵眼炸糕"的标题是整句，拿整句去高德搜不准；"酒店退房寄存行李"这种可能搜到不相干的地方，配上别处的照片
    m = _PLACE_MARK_RE.search(text)
    # 优先取「」里的名字，否则取时间后面第一段
    head = title or (m.group(1).strip() if m else re.split(r"[，,。；;：:\s（(]", _LEAD_TIME_RE.sub("", text), maxsplit=1)[0][:24])
    return ScenicSpot(  # 建条目
        toponym=head or text[:24], toponym_desc=text,  # 名字和完整文字
        toponym_image="", toponym_image_list=[],  # 图片先空着，后面补
        city=str(activity.get("city") or ""), activity_type=str(activity.get("type") or "attraction"),
        start_time=str(activity.get("start_time") or ""), end_time=str(activity.get("end_time") or ""),
    )  # 条目写完了

def _fallback_title(markdown: str, days: int) -> str:  # 生成标题的兜底
    """清单标题：用正文的第一行，没有就叫"N 天行程规划"
    """
    for line in (markdown or "").splitlines():  # 每一行
        head = line.strip().lstrip("#＊* ").strip()  # 去掉标题符号
        if head:  # 有字
            return head[:30]  # 取前 30 个字
    return f"{days} 天行程规划"  # 都没有就写几天行程


def _plan_from_structure(days: list[dict], markdown: str = "") -> TravelItinerary:  # 由逐日结构生成清单：有结构就按结构来，不再问模型
    """直接用状态里检查过的 itinerary_body 拼一份清单，不经过任何模型"""
    out: list[ItineraryDay] = []  # 每天放这
    for d in days or []:  # 每一天
        if not isinstance(d, dict):  # 防止传了奇怪的东西
            continue  # 跳过
        items = [  # 这天的时段
            ItineraryItem(  # 建时段
                time=label,  # 时段名
                # 每条转成条目
                scenic_spots_list=[_spot_from_text(t) for t in (d.get(key) or []) if t],
            )  # 时段写完了
            for key, label in _SLOT_TIME_LABELS if d.get(key)  # 只留有内容的时段
        ]  # 列表写完了
        out.append(ItineraryDay(  # 记下这一天
            id=uuid.uuid4().hex[:12],  # 随机 id
            day=f"第{d.get('day')}天",  # 第几天
            itinerary=items,  # 时段
        ))  # 这一天写完了
    # 标题用行程经过的城市，比如"上海·天津 4 日行程"。markdown 第一行是代码写的引导语
    # （"已按 4 天行程生成如下安排："），拿来当标题不合适，只在没有城市时兜底
    cities = [c for c in dict.fromkeys(
        str(a.get("city") or "").strip() for d in days or [] if isinstance(d, dict)
        for key, _ in _SLOT_TIME_LABELS for a in (d.get(key) or [])
        if isinstance(a, dict) and a.get("type") != "transfer") if c]
    if not cities:  # 历史字符串结构没有 activity.city，继续读 day.city
        cities = [c for c in dict.fromkeys(str(d.get("city") or "").strip() for d in days or [] if isinstance(d, dict)) if c]
    # 标题：城市加天数，没城市就用兜底
    title = f"{'·'.join(cities)} {len(out)} 日行程" if cities else _fallback_title(markdown, len(out))
    return TravelItinerary(title=title, itinerary_list=out)  # 打包成清单

def _clean_keyword(name: str) -> str:  # 清理地名：去掉序号和括号，搜得更准
    """整理一下景点名再拿去高德搜：去掉"1.""2、"这种序号和括号里的备注

    比如"1.杭州东站（返程）"原样搜是搜不到的
    """
    name = re.sub(r"^\s*\d+\s*[.、．:：]\s*", "", name)  # 去掉开头的序号
    name = re.sub(r"[（(][^（）()]*[)）]", "", name)  # 去掉括号里的内容
    return name.strip()  # 去掉首尾空白

# ============== 给景点补坐标和图片 ==============

# 这些不是地图上搜得到的地点：车次（G1236、C2602次）、航班号（CA1501、3U8888）、返程/抵达这类动作，
# 还有代码补位的"自由安排"（见 itinerary_tools._ITINERARY_FILL，里面只有泛泛的建议，没有具体地点）。
# 拿去搜要么搜不到白花配额，要么搜到一个不相干的地方，把坐标标错
_NOT_A_PLACE_RE = re.compile(
    # 车次、航班号、返程这些都不是地点
    r"(?<![A-Za-z0-9])(?:[GDCZTKSYL]\d{1,5}|(?:[A-Z][A-Z0-9]|\d[A-Z])\d{3,4})(?![0-9])|返程|回程|抵达|航班|自由安排"
)  # 正则写完了
_PAREN_RE = re.compile(r"[（(]([^（）()]+)[)）]")  # 取括号里的内容

# 搜过的就记下来：同一份清单里"汉庭酒店"出现好几天，用户改个预算行程重出一遍，都不用再查。
# 只记搜到了 / 确定没有的；被限流、网络错的不记，下次还会再查
_POI_CACHE: dict[tuple[str, str], dict | None] = {}
_POI_CACHE_MAX = 2000  # 坐标缓存最多存多少条


def _not_a_place(name: str) -> bool:  # 判断这个名字是不是地点
    """车次、航班、返程、光一个城市名，这些都不拿去搜"""
    cleaned = _clean_keyword(name).removesuffix("市")  # 清理后再去掉"市"
    return bool(_NOT_A_PLACE_RE.search(name)) or cleaned in CITY_PROVINCE  # 命中车次返程，或者就是城市名，都不算地点


def _search_city(name: str, day_city: str) -> str:  # 这个条目该在哪座城搜
    """在哪个城市里搜：名字括号里写了城市（"汉庭酒店（上海）"）就用它，否则用当天所在城市"""
    m = _PAREN_RE.search(name)  # 取括号里的内容
    inner = (m.group(1).strip().removesuffix("市") if m else "")  # 去掉"市"
    return inner if inner in CITY_PROVINCE else day_city  # 括号里是城市就用它，否则用当天的城市


# 搜地点：几个关键词挨个试，第一个搜到的就用
async def _search_poi(client: httpx.AsyncClient, city: str, keywords: list[str]) -> dict | None:
    """按顺序换着关键词搜，返回第一个搜到的地点；city 不为空时只在这个城市里搜"""
    for kw in keywords:  # 每个关键词
        key = (city, kw)  # 缓存键
        if key in _POI_CACHE:  # 查过了
            if _POI_CACHE[key] is not None:  # 查到过
                return _POI_CACHE[key]  # 直接用
            continue  # 查过没结果，试下一个
        params = {"keywords": kw, "offset": 1}  # 搜索参数，只要第一条
        if city:  # 有城市就限定城市
            params.update(city=city, citylimit="true")   # 不限城市的话，"城隍庙"会搜到别的城市去
        # 过闸门去搜
        data = await amap_client.get_json(client, "place_text", "https://restapi.amap.com/v3/place/text", params)
        if data is None or data.get("status") != "1":  # 搜失败了
            continue                                     # 被拒或出错：不记缓存，换下一个词试
        poi = (data.get("pois") or [None])[0]  # 取第一条，没有就是 None
        if len(_POI_CACHE) >= _POI_CACHE_MAX:  # 缓存满了
            _POI_CACHE.pop(next(iter(_POI_CACHE)))  # 踢掉最早的
        _POI_CACHE[key] = poi  # 存进缓存，没结果也存，省得重复搜
        if poi:  # 搜到了
            return poi  # 交回
    return None  # 都没搜到


def _apply_poi(spot: ScenicSpot, poi: dict) -> None:  # 把搜到的坐标和图片写到条目上
    """把搜到的坐标和照片填进景点（已经有的不覆盖）"""
    if spot.longitude is None and poi.get("location"):  # 还没坐标，而且搜到了坐标
        try:  # 格式可能不对
            lng, lat = poi["location"].split(",")[:2]  # 拆经纬度
            spot.longitude, spot.latitude = float(lng), float(lat)  # 写到条目上
        except (ValueError, IndexError):  # 格式不对
            pass  # 不写
    photos = [  # 取图片列表
        p["url"].replace("http://", "https://")  # 统一用 https，不然 https 页面里加载不出来
        for p in (poi.get("photos") or []) if p.get("url")  # 只要有地址的图片
    ]  # 列表写完了
    if not spot.toponym_image and photos:  # 还没封面，又有图片
        spot.toponym_image = photos[0]  # 用第一张
    if not spot.toponym_image_list and photos:  # 还没图片列表，又有图片
        spot.toponym_image_list = photos  # 写进去
    # 没照片但有坐标：用一张带标记的小地图当封面，前端每个景点至少有张图。
    # 地址指向后端代理，不能直接写高德的地址——那样 key 会跟着存进数据库、发到浏览器（app/services/static_map.py）
    if not spot.toponym_image and spot.longitude is not None:
        spot.toponym_image = static_map_url(spot.longitude, spot.latitude)  # 没图片但有坐标，用静态地图当封面


async def _enrich_spots(plan: TravelItinerary, day_cities: list[str] | None = None) -> None:  # 给清单补坐标和图片
    """用高德地点搜索给景点补坐标和图片

    清单是按行程文字拼的，本身没有图片和经纬度。先用整理过的景点名搜，搜不到再用原名搜。
    day_cities[i] 是第 i 天在哪座城，有就只在那座城里搜。
    同名的景点只搜一次；车次、航班、返程这类不是地点的不搜。
    高德的坐标和前端用的腾讯地图是同一个坐标系，不用转换
    """
    if not settings.amap_api_key:  # 没配高德 key
        return  # 不补
    groups: dict[tuple[str, str], list[ScenicSpot]] = {}  # 同一座城同一个名字只查一次
    total = skipped = 0  # 总条目数和跳过数
    for i, day in enumerate(plan.itinerary_list):  # 每一天
        day_city = (day_cities[i] if day_cities and i < len(day_cities) else "") or ""  # 这天的城市
        for item in day.itinerary:  # 每个时段
            for spot in item.scenic_spots_list:  # 每个条目
                total += 1  # 总数加 1
                if spot.longitude is not None and spot.toponym_image:  # 已经有坐标和封面
                    continue  # 跳过
                if spot.activity_type in ("transfer", "free_time") or _not_a_place(spot.toponym):
                    skipped += 1  # 跳过数加 1
                    continue  # 跳过
                city = _search_city(spot.toponym, spot.city or day_city)  # activity.city 是新真源
                # 按城市和名字分组
                groups.setdefault((city, _clean_keyword(spot.toponym) or spot.toponym), []).append(spot)

    async with httpx.AsyncClient(timeout=8) as client:  # 开一个 HTTP 客户端
        found = await asyncio.gather(*(  # 并发搜，闸门会按 QPS 排队
            # 搜索关键词：清理后的名字加原文
            _search_poi(client, city, list(dict.fromkeys([kw] + [s.toponym for s in spots])))
            for (city, kw), spots in groups.items()  # 每一组
        ))  # 等全部搜完
    filled = 0  # 补上了几个
    for spots, poi in zip(groups.values(), found):  # 每组配上搜到的结果
        if poi:  # 搜到了
            for spot in spots:  # 这组的每个条目
                _apply_poi(spot, poi)  # 写坐标和图片
            filled += len(spots)  # 累加
    app_logger.info(f"🗺️ 清单补坐标：{total} 个条目，跳过非地点 {skipped} 个，"  # 记一条
                    f"去重后查 {len(groups)} 个名字，补上 {filled} 个")  # 日志接上一行

async def _enrich_routes(plan: TravelItinerary) -> None:  # 给清单补每天的路线
    """用高德驾车路线给每天补路线

    每天按景点顺序，相邻两个景点之间查一条驾车路线，把坐标排成 [纬度,经度,...] 存进 route_polylines。
    某一段查失败就存空列表，前端会画直线。
    （以前用腾讯的路线接口，它每天的调用次数很容易用完，就换成了高德，坐标系是一样的）
    """
    if not settings.amap_api_key:  # 没配高德 key
        return  # 不补
    url = "https://restapi.amap.com/v3/direction/driving"  # 高德驾车路线的地址

    async def _route(client: httpx.AsyncClient, a, b) -> list[float]:  # 查两点之间的路线，返回经纬度串
        """查 a 到 b 的一段驾车路线，坐标排成 [纬度,经度,...]；查失败返回空列表"""
        data = await amap_client.get_json(client, "driving", url, {  # 过闸门去查
            "origin": f"{a.longitude},{a.latitude}",  # 高德的参数是经度在前
            "destination": f"{b.longitude},{b.latitude}",  # 终点
        })  # 请求写完了
        try:  # 返回可能格式不对
            steps = data["route"]["paths"][0]["steps"]  # 取路线的每一步
            flat: list[float] = []  # 结果放这
            for step in steps:  # 每一步
                for pair in step["polyline"].split(";"):  # 每个坐标点
                    lng, lat = pair.split(",")[:2]  # 拆经纬度
                    flat.extend([float(lat), float(lng)])  # 按纬度、经度放进去
            return flat  # 交回路线
        except Exception:  # 查不到就算了
            return []          # 这段失败就存空的，前端画直线

    # 每一段路线互不影响：所有天、所有相邻两个景点一起查（发多快由闸门管），查完再按原来的顺序放回每一天
    async with httpx.AsyncClient(timeout=8) as client:
        per_day = []  # 每天的查询任务
        for day in plan.itinerary_list:  # 每一天
            spots = [  # 这天有坐标的条目
                s for item in day.itinerary for s in item.scenic_spots_list  # 遍历每个时段的条目
                if s.latitude is not None and s.longitude is not None  # 只要有坐标的
            ]  # 列表写完了
            per_day.append((day, [_route(client, a, b) for a, b in zip(spots, spots[1:])]))  # 相邻两点查一条路线
        results = await asyncio.gather(*(asyncio.gather(*coros) for _, coros in per_day))  # 每天内部并发，天与天也并发
        for (day, _), routes in zip(per_day, results):  # 每天配上结果
            if routes:  # 有路线
                day.route_polylines = list(routes)  # 写到这一天上


def _plan_defect(plan: TravelItinerary, expected_days: int = 0) -> str:  # 检查清单能不能用，能用返回空串
    """存之前检查一下清单能不能用：返回问题说明，空字符串表示没问题

    同一个会话的清单每次都是覆盖更新的。要是传进来的逐日结构是空的或天数不对，
    不检查就会把一份好好的清单盖成空壳。所以不能用的清单不许存
    """
    days = plan.itinerary_list  # 取每一天
    if not days:  # 一天都没有
        return "清单为空（0 天）"  # 返回原因
    spots = sum(len(item.scenic_spots_list) for day in days for item in day.itinerary)  # 数一共多少条目
    if spots == 0:  # 一条都没有
        return f"清单 {len(days)} 天但无任何景点条目"  # 返回原因
    if expected_days and len(days) != expected_days:  # 天数不对
        return f"天数不符（清单 {len(days)} 天，应为 {expected_days} 天）"  # 返回原因
    return ""  # 能用


async def _latest_plan(db: AsyncSession, conversation_id) -> ItineraryPlan | None:  # 查这个会话最新的那份清单
    """这个会话最新的那份清单（一个会话只保留一份，每次重新生成都是覆盖它）"""
    return (await db.execute(  # 执行查询
        select(ItineraryPlan)  # 查清单表
        .where(ItineraryPlan.conversation_id == conversation_id)  # 只查这个会话的
        .order_by(ItineraryPlan.created_at.desc())  # 最新的排前面
        .limit(1)  # 只要一条
    )).scalar_one_or_none()  # 取一条，没有就是 None


async def latest_plan_id(db: AsyncSession, conversation_id) -> str | None:  # 查最新清单的 id
    """这个会话已有清单的 id，还没有就返回 None。行程没变的那几轮用它把清单按钮再挂一次"""
    row = await _latest_plan(db, conversation_id)  # 查最新那份
    return row.plan_id if row is not None else None  # 有就返回 id


async def generate_plan(  # 生成清单并存库，失败就抛异常
        db: AsyncSession, conversation_id: uuid.UUID, markdown: str,  # 数据库会话、会话 id、正文
        structure: list[dict] | None = None,  # 逐日结构
) -> Mapped[str]:  # 返回清单 id
    """把行程整理成清单存进数据库，返回清单 id（失败就抛异常，调用方推一条"生成失败"）

    清单直接用 structure（状态里检查过的 itinerary_body）逐条拼，不经过任何模型：和聊天里的行程正文逐条一致，
    哪天、哪个时段、写了什么都一样。以前先让 DeepSeek 从正文里重新提炼一遍，它按"景点"挑，午餐、退房这类会被丢掉，
    还会按常识自己补介绍，每次多等 30 秒左右，后来去掉了。markdown 在没有城市时拿来当标题，开头的已确认段给质检对照
    """
    expected_days = len(structure) if structure else 0  # 应该有几天
    if not structure:  # 没有结构
        raise ValueError("没有结构化行程（itinerary_body），无法生成清单")  # 生成不了，抛异常
    plan = _plan_from_structure(structure, markdown)  # 按结构生成
    # structure 本身是空壳或天数不对时，宁可不存，也不能把上一版清单盖掉
    defect = _plan_defect(plan, expected_days)
    if defect:  # 清单有问题
        raise ValueError(f"行程清单不可用（{defect}），已放弃落库以保护上一版清单")  # 不存，保护上一版清单

    # 补上景点坐标、封面图和每天的路线；补不上也照样存
    try:
        # 旧字符串结构才回退 day.city；新结构由每条 activity.city 决定
        day_cities = [str(d.get("city") or "") for d in (structure or []) if isinstance(d, dict)]
        await _enrich_spots(plan, day_cities)   # 景点坐标和封面图
        await _enrich_routes(plan)  # 每天的路线（前端按天画路线图要用）
    except Exception:  # 补坐标失败
        app_logger.warning("行程POI/路线增强失败（不带坐标和图片照样落库）", exc_info=True)  # 记一条，不带坐标也照样存

    # 一个会话只留一份清单：有就覆盖，没有就新建
    row = await _latest_plan(db, conversation_id)

    if row is not None:  # 已经有清单
        row.plan_data = plan.model_dump()  # 覆盖内容，id 不变，前端的入口不失效
        row.status = 1  # 状态设成可用
        app_logger.info(f"行程清单已覆盖更新: {row.plan_id} ({plan.title})")  # 记一条
    else:  # 第一次生成
        row = ItineraryPlan(  # 新建一行
            plan_id=str(uuid.uuid4()),  # 清单 id
            conversation_id=conversation_id,  # 属于哪个会话
            plan_data=plan.model_dump(),  # 清单内容
            status=1,  # 状态
        )  # 新行写完了
        db.add(row)  # 放进会话
        app_logger.info(f"行程清单已生成: {row.plan_id} ({plan.title})")  # 记一条
    await db.commit()  # 提交

    # 存好以后在后台给清单打个分，有问题记告警，不耽误这一轮。正文开头"已确认的交通与住宿"是代码写的，给裁判当对照基准
    head, sep, _ = (markdown or "").partition("### 详细行程")
    schedule_quality_check(plan.model_dump(), head.strip() if sep else "", structure=structure)
    return row.plan_id  # 交回清单 id
