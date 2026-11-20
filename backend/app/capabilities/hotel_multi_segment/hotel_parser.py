"""把酒店 MCP 返回的原文解析成门店候选或品牌候选

这是全项目唯一一份酒店解析代码，hotel_multi_segment 每段查完都用它解析。

解析分两层：先按真实样本的格式取（mcp_parsers.parse_hotel_rows），取不到再走兼容解析
（在返回里找"最像酒店记录"的那组字典，按几种可能的字段名取值，中英文都认）。
两层都取不到门店，就返回空列表，由调用方改成给连锁品牌（brand_fallback）
"""
import json  # json：酒店返回的是 JSON
import re  # re：从文字里抠数字
from datetime import date as _date  # 算住几晚
from typing import Any, Optional  # 类型提示

from langchain_core.tools import BaseTool  # 工具基类

from app.capabilities.hotel_multi_segment.hotel_skill_schema import HotelBrand, HotelOption  # 酒店卡片的两种候选
from app.tools.mcp_parsers import mcp_text, parse_hotel_rows  # 统一成文字、按样本解析
from app.tools.mcp_tools import get_all_mcp_tools  # 取全部 MCP 工具
from app.utils.logger import app_logger  # 全项目共用的日志对象

# ==================== 查不到报价时给的连锁品牌 ====================
# 每个档位几个常见的连锁品牌（大家都知道的，不写具体门店和实时价格，免得和真实报价搞混）。
# 全项目只有这一份，快速通道给品牌时也从这里取
_BRANDS: dict[str, list[str]] = {
    "any_hotel": ["全季", "亚朵", "汉庭", "希尔顿", "万豪", "途家民宿"],  # 不限时只作跨档位品牌兜底
    "economy_hotel": ["如家", "汉庭", "7 天", "锦江之星", "格林豪泰", "莫泰"],  # 经济型的品牌候选
    "comfort_hotel": ["全季", "亚朵", "桔子", "维也纳", "麗枫", "和颐"],  # 舒适型品牌候选
    "star_hotel": ["希尔顿", "万豪", "洲际", "香格里拉", "凯悦", "雅高"],  # 高端豪华品牌候选
    "hostel": ["花间堂", "途家民宿", "小猪民宿", "美团民宿"],  # 民宿的品牌候选
    "youth_hostel": ["国际青年旅舍（YHA）", "万里路青年旅舍", "如家青旅"],  # 青旅的品牌候选
}  # 表写完了
# priceLevel 的文字 → 档位（认不出来按不限，避免把“不限”偷偷缩成经济型）
_LEVEL_HINTS = (
    ("youth_hostel", ("青年", "青旅", "YHA")),  # 这些词说明要青旅
    ("hostel", ("民宿", "客栈", "公寓")),  # 这些词说明要民宿
    ("comfort_hotel", ("舒适", "中档", "三星")),  # 舒适型单独查询 3～4 星
    ("star_hotel", ("星级", "高端", "豪华", "五星", "四星")),  # 这些词说明要高端豪华
    ("economy_hotel", ("经济", "快捷", "低", "预算")),  # 这些词说明要经济型
    ("any_hotel", ("不限", "任意", "都可以")),  # 不限制酒店星级
)  # 元组写完了
# 档位 → 查酒店时 starRatings 传什么
_STAR_RATINGS = {
    "any_hotel": [0.0, 5.0],  # 不限就覆盖完整范围
    "economy_hotel": [0.0, 3.0],  # 经济型查 3 星以下
    "comfort_hotel": [3.0, 4.0],  # 舒适型查 3～4 星
    "star_hotel": [4.0, 5.0],  # 高端豪华查 4～5 星
    "hostel": [0.0, 5.0],  # 民宿不限星级
    "youth_hostel": [0.0, 5.0],  # 青旅不限星级
}  # 表写完了

# 酒店查询工具：按名字找（和 app/tools/mcp_tools.get_hotel_tools 用一样的关键词）
_HOTEL_TOOL_HINTS = ("searchhotels", "find-hotels")

# ==================== 字段可能叫的名字（中英文都认，服务端改了字段名也能解析） ====================
# _NAME_KEYS 存
_NAME_KEYS = ("hotelname", "hotel_name", "hotel", "name", "title", "酒店名称", "店名", "名称")
# 兼容层：总价可能叫这些名字
_TOTAL_KEYS = ("totalprice", "total_price", "totalamount", "total_amount", "total", "总价", "合计", "总计")
_NIGHT_KEYS = (  # 兼容层：每晚价可能叫这些名字
    "pricepernight", "price_per_night", "nightlyprice", "nightly_price",  # 英文写法
    "avgprice", "avg_price", "unitprice", "price", "每晚", "单价", "均价",  # 其他写法和中文写法
)  # 元组写完了
# 兼容层：评分可能叫这些名字
_RATING_KEYS = ("starrating", "star_rating", "star", "rating", "score", "评分", "星级", "钻级")
_ADDR_KEYS = ("address", "addr", "location", "position", "地址", "位置", "详细地址")  # 兼容层：地址可能叫这些名字
# aigohotel 返回的价格是一个嵌套的对象：
#   "price": {"message":"查价成功。1晚总价：193CNY（约193CNY/晚）","hasPrice":true,"lowestPrice":193.0}
# 所以先取 price 里面的字段
_PRICE_OBJ_KEYS = ("price", "priceinfo", "pricing")
# 价格嵌套对象里，每晚价可能叫这些名字
_PRICE_NIGHT_KEYS = ("lowestprice", "pricepernight", "nightlyprice", "pernightprice", "avgprice")
_PRICE_TOTAL_KEYS = ("totalprice", "totalamount", "total")  # 价格嵌套对象里，总价可能叫这些名字

# 查询工具找到一次就存起来，下次直接用
_QUERY_TOOL: Optional[BaseTool] = None


# ==================== 档位 / 日期 / 数值小工具 ====================

def _level_of(price_level: str) -> str:  # 把档位说法转成内部类型
    """档位文字 → 档位（认不出来按不限，不能擅自缩窄用户选择）"""
    text = price_level or ""  # 防止 None
    for level, hints in _LEVEL_HINTS:  # 每种类型的关键词
        if any(hint in text for hint in hints):  # 命中一个
            return level  # 就是这种类型
    return "any_hotel"  # 都没命中按不限


def stay_nights(check_in: str, check_out: str) -> int:  # 算住几晚，算不出至少 1 晚
    """住几晚 = 离店日 - 入住日；日期不对或者倒过来了就按 1 晚算"""
    try:  # 日期可能写错
        # 退房减入住
        span = (_date.fromisoformat(str(check_out)[:10]) - _date.fromisoformat(str(check_in)[:10])).days
        return span if span > 0 else 1  # 至少 1 晚
    except ValueError:  # 写错了
        return 1  # 按 1 晚算


def _to_number(value: Any) -> float:  # 从各种写法里抠数字
    """从任意形态取值里抠出数字（'¥302' / '302元' / '4.5分' / 302 → 302.0）；取不到返回 0"""
    if isinstance(value, (int, float)):  # 本来就是数字
        return float(value)  # 直接转小数
    hit = re.search(r"\d+(?:\.\d+)?", str(value or ""))  # 从文字里找第一个数字
    return float(hit.group()) if hit else 0.0  # 有就转，没有返回 0



# ==================== 第 1 种：直接当 JSON 解析 ====================

def _load_structured(text: str) -> Any:  # 尽量把文字解析成 JSON
    """把返回的文字解析成 Python 对象（整段当 JSON）"""
    try:  # 可能解析失败
        return json.loads((text or "").strip())  # 解析
    except (ValueError, TypeError):  # 解析失败
        return None  # 返回 None


# ==================== 第 2 种：按可能的字段名去取 ====================

def _pick(record: dict, keys: tuple[str, ...]) -> Any:  # 按几种可能的名字取值
    """按几种可能的字段名取值（不区分大小写和下划线）；取不到返回 None"""
    # 字段名统一一下：去掉下划线和空白，转小写
    flat = {"".join(str(k).replace("_", "").split()).lower(): v for k, v in record.items()}
    for key in keys:  # 每个名字
        value = flat.get(key)  # 取这个键
        if value not in (None, "", [], {}):  # 不是空的
            return value  # 交回去
    return None  # 都没有


def _as_text(value: Any) -> str:  # 值转成干净的字符串
    """任意取值转文本"""
    return str(value).strip()  # 转字符串，去掉首尾空白


def _numeric(record: dict, keys: tuple[str, ...]) -> float:  # 按几种可能的名字取一个数字
    """按几种可能的字段名取一个数字（跳过字典和列表，免得把嵌套的 price 对象当成价格）"""
    # 字段名统一一下：去掉下划线和空白，转小写（和 _pick 一样）
    flat = {"".join(str(k).replace("_", "").split()).lower(): v for k, v in record.items()}
    for key in keys:  # 每个名字
        value = flat.get(key)  # 取这个键
        if isinstance(value, (int, float, str)) and _to_number(value):  # 能抠出数字
            return _to_number(value)  # 交回去
    return 0.0  # 都没有返回 0


def _price_pair(record: dict, nights: int) -> tuple[float, float]:  # 算总价和每晚价，缺一个就用另一个算
    """取（总价, 每晚价格）：先看嵌套的 price 对象，再看普通字段，缺一个就按晚数换算出来

    aigohotel 的 price 是个对象，里面有 lowestPrice（每晚价），所以：
    lowestPrice 当每晚价格；没给总价就用 每晚价格 × 晚数 算
    """
    total = night = 0.0  # 默认都是 0
    # 先找价格的嵌套对象
    nested = next((v for v in (_pick(record, (k,)) for k in _PRICE_OBJ_KEYS) if isinstance(v, dict)), None)
    if nested:  # 有嵌套对象
        night = _numeric(nested, _PRICE_NIGHT_KEYS)  # 取每晚价
        total = _numeric(nested, _PRICE_TOTAL_KEYS)  # 取总价
    # 没取到就在外层再找
    total, night = total or _numeric(record, _TOTAL_KEYS), night or _numeric(record, _NIGHT_KEYS)
    if not total and night:  # 只有每晚价
        total = night * nights  # 乘晚数算总价
    elif total and not night:  # 只有总价
        night = total / nights  # 除以晚数算每晚价
    return total, night  # 交回两个价格


def _record_score(record: dict) -> int:  # 给一条记录打分：像不像酒店
    """看一个字典有多像酒店记录：名称、价格、评分、地址这几类字段对上的越多越像"""
    return sum(1 for keys in (_NAME_KEYS, _NIGHT_KEYS, _RATING_KEYS, _ADDR_KEYS)  # 名字、价格、评分、地址，有一样算一分
               if _pick(record, keys) not in (None, "", [], {}))  # 值不是空的才算


def _best_record_list(node: Any, depth: int = 0) -> list[dict]:  # 在任意结构里找最像酒店列表的那组字典
    """在数据里一层层找最像酒店列表的那组字典（按平均像不像打分，免得选中城市列表、分页信息这类数组）"""
    best: list[dict] = []  # 目前最好的列表
    best_score = 0  # 目前最好的分数
    if depth > 6:  # 套得太深就不找了
        return best  # 返回目前的结果
    if isinstance(node, dict):  # 字典
        for value in node.values():  # 看每个值
            found = _best_record_list(value, depth + 1)  # 递归找
            score = sum(_record_score(item) for item in found) / len(found) if found else 0  # 算这组的平均分
            if found and score > best_score:  # 比之前的好
                best, best_score = found, score  # 记下来
    elif isinstance(node, list):  # 列表
        dicts = [item for item in node if isinstance(item, dict)]  # 只看字典类型的元素
        if dicts:  # 有字典
            avg = sum(_record_score(item) for item in dicts) / len(dicts)  # 算平均分
            # 平均要对上名称、价格、评分、地址里的两类以上，才算是酒店列表
            if avg >= 2:                          # 至少得有名称 + 一个数字，才算候选列表
                return dicts  # 这一层就是，直接返回
        for item in node:  # 否则往元素里找
            found = _best_record_list(item, depth + 1)  # 递归找
            score = sum(_record_score(r) for r in found) / len(found) if found else 0  # 算这组的平均分
            if found and score > best_score:  # 比之前的好
                best, best_score = found, score  # 记下来
    return best  # 交回最好的


# ==================== 一条原始记录 → HotelOption（价格统一换算） ====================

def _normalize_hotel(record: dict, index: int, nights: int) -> Optional[HotelOption]:  # 把一条记录转成候选，没名字返回 None
    """一条记录 → HotelOption：必须有门店名；价格用 _price_pair 统一"""
    name = _as_text(_pick(record, _NAME_KEYS))  # 取名字
    if not name:  # 没名字
        return None  # 不要
    total, night = _price_pair(record, nights)  # 算两个价格
    return HotelOption(  # 建候选
        hotel_id=f"h{index}",  # 编号，后面还会重新编
        hotelName=name,  # 酒店名
        totalPrice=total,  # 总价
        pricePerNight=night,  # 每晚价
        starRating=_to_number(_pick(record, _RATING_KEYS)),  # 评分
        address=_as_text(_pick(record, _ADDR_KEYS)),  # 地址
    )  # 候选写完了


def hotels_from_raw(raw: Any, nights: int, limit: int) -> list[HotelOption]:  # 把酒店返回变成候选：先按样本取，取不到走兼容层
    """原文 → 门店候选（两种解析都试；都解析不出来返回空列表，调用方改成给品牌）

    1. 先按真实样本里的格式取（mcp_parsers.parse_hotel_rows，快速通道也走这里）。每晚价是 lowestPrice，
       总价 = 每晚价 × 晚数；
    2. 取不到再走兼容解析（上面那套按字段名找的代码）：酒店 MCP 不稳定，返回的结构不一定总和样本一样。
       以前只凭两份正常返回的样本就把这一层删了，证据不够，后来原样恢复。
       走到这一层会打警告、记指标 routemind_mcp_parse_fallback_total{tool="searchHotels"}：
       哪天想再删，先看这个数是不是一直为 0
    """
    rows = parse_hotel_rows(raw)  # 按样本的格式解析
    options = [HotelOption(  # 每条转成候选
        hotel_id=f"h{i}", hotelName=r["name"], pricePerNight=r["price_per_night"],  # 编号、酒店名、每晚价
        # 总价按晚数算，再加评分和地址
        totalPrice=r["price_per_night"] * max(1, nights), starRating=r["star_rating"], address=r["address"],
    ) for i, r in enumerate(rows, 1)]  # 列表写完了
    if not options:  # 按样本没解析出来
        text = mcp_text(raw)  # 统一成文字
        structured = _load_structured(text)  # 试着解析成 JSON
        records = _best_record_list(structured) if structured is not None else []  # 在结构里找最像酒店的列表
        options = [opt for i, rec in enumerate(records, 1)  # 逐条转成候选
                   if (opt := _normalize_hotel(rec, i, nights)) is not None]  # 海象运算符：转成功才留下
        if options:  # 兼容层起作用了
            from app.core.metrics import MCP_PARSE_FALLBACK  # 放函数里 import
            MCP_PARSE_FALLBACK.labels("searchHotels").inc()  # 记指标，看数据源的格式是不是变了
            # 记一条
            app_logger.warning(f"🏨 酒店返回的格式和样本不一样，已走兼容解析：原始 {len(text)} 字 → {len(options)} 家")
    app_logger.info(f"🏨 酒店解析：门店候选 {len(options)} 个（取前 {limit} 个）")  # 记一条
    return options[:limit]  # 只取前几家


def brand_fallback(price_level: str) -> list[HotelBrand]:  # 查不到时给品牌候选，不猜价格
    """查不到实时报价时，按档位给几个常见连锁品牌（不编门店和价格）"""
    level = _level_of(price_level)  # 判断是哪种档位
    return [HotelBrand(brand_id=f"b{i}", brandName=name)  # 每个品牌一个候选
            for i, name in enumerate(_BRANDS[level], 1)]  # 编号从 1 开始


# ==================== 找酒店查询工具、拼参数 ====================

async def resolve_hotel_tool() -> Optional[BaseTool]:  # 找酒店工具
    """找到酒店查询工具：名字里有 searchhotels 或 find-hotels 的（和 get_hotel_tools 一样）

    要用 get_all_mcp_tools() 拿到的原始工具，因为这里要解析返回的完整原文
    """
    global _QUERY_TOOL  # 要改模块级变量，声明一下
    if _QUERY_TOOL is not None:  # 之前找到过
        return _QUERY_TOOL  # 直接用
    for item in await get_all_mcp_tools():  # 遍历全部 MCP 工具
        name = getattr(item, "name", "").lower()  # 工具名转小写
        if any(hint in name for hint in _HOTEL_TOOL_HINTS):  # 名字带这些词就是
            _QUERY_TOOL = item  # 存起来
            app_logger.info(f" 复用酒店查询工具：{item.name}")  # 记一条
            return _QUERY_TOOL  # 交回工具
    app_logger.warning("⚠️ 未找到酒店查询工具（searchHotels / find-hotels），将走品牌兜底")  # 没找到，后面会走品牌候选
    return None  # 返回 None


def build_args(  # 拼酒店工具的查询参数
    tool: BaseTool, city: str, check_in_date: str, nights: int,  # 工具、城市、入住日期、晚数
    guest_count: int, price_level: str, max_options: int,  # 人数、档位、数量上限
    *, price_min: float | None = None, price_max: float | None = None,
    star_min: float | None = None, star_max: float | None = None,
    required_tags: list[str] | None = None, criteria_label: str = "",
) -> dict:  # 返回参数字典
    """拼查酒店的参数（aigohotel searchHotels 的参数是嵌套的）

    searchHotels 必填 originQuery、place、placeType（填"城市"这类中文），
    入住日期、晚数、人数放在 checkInParam 里，星级筛选放在 filterOptions 里，条数放在 size 里
    """
    stars = list(_STAR_RATINGS[_level_of(price_level)])  # 按档位取星级范围
    if star_min is not None:
        stars[0] = max(0.0, min(5.0, float(star_min)))
    if star_max is not None:
        stars[1] = max(0.0, min(5.0, float(star_max)))
    if stars[0] > stars[1]:
        stars = [stars[1], stars[0]]
    args = {  # 返回参数
        "originQuery": " ".join(v for v in (
            city, f"{price_level}酒店", f"{nights}晚", f"{guest_count}人", criteria_label,
        ) if v),  # 自然语言的查询描述
        "place": city, "placeType": "城市",  # 地点和地点类型
        "checkInParam": {  # 入住信息
            "checkInDate": check_in_date, "stayNights": nights, "adultCount": guest_count,  # 入住日期、晚数、人数
        },  # 字典写完了
        "filterOptions": {"starRatings": stars},  # 筛选星级
        "size": max_options,  # 最多几家
    }  # 参数写完了
    # aigohotel searchHotels 原生支持最高价和硬标签；其他兼容工具不强塞未知字段，
    # 但返回后仍会由服务端执行同样的确定性过滤。
    if "searchhotels" in str(getattr(tool, "name", "")).lower():
        tags: dict[str, Any] = {}
        if price_max is not None:
            tags["maxPricePerNight"] = float(price_max)
        if required_tags:
            tags["requiredTags"] = list(required_tags)
        if tags:
            args["hotelTags"] = tags
    return args


__all__ = [  # 对外公开的名字
    "hotels_from_raw",  # 解析入口
    "brand_fallback",  # 品牌候选
    "resolve_hotel_tool",  # 找工具
    "build_args",  # 拼参数
    "stay_nights",  # 算晚数
]  # 列表写完了
