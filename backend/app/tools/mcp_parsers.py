"""解析 MCP 返回的原文：12306 车票、航班和票价、高德驾车路线、酒店，还有查询要用的城市 → 机场码 / 城市码 / 坐标表

只负责把文字变成结构化的字段，不调用任何工具。解析不出来就返回空，不编。

每个函数认的格式都对着真实样本写（tests/fixtures/mcp_samples/，由 tools/record_mcp_samples.py 录），
tests/test_mcp_parsers.py 拿这些样本逐字段核对。以前这里有不少"万一字段改名了"的兜底分支
（十几个可能的票价字段名、三种 JSON 套法、正则从原文里抠数字），样本录下来一对，一条都用不上，后来都删了。
服务端哪天真改了格式：重新录一次样本，测试会直接指出哪个字段对不上，再照着改，不要回到"多猜几种"
"""
import ast  # ast：飞常准返回的是 Python 字面量，不是 JSON
import json  # json：高德和酒店返回的是 JSON
import re  # re：12306 返回的是文本，靠正则抠
from typing import Any  # Any：MCP 原文什么样都可能


# ===== 12306 结果解析 =====
# 车票工具不给模型用：高铁卡片、直查通道、快速通道都是代码自己调 12306，再用下面这个函数解析
_TRAIN_ROW_RE = re.compile(
    r"^([A-Z]\d{1,4})\s+(.+?)\(telecode:[^)]*\)\s*->\s*(.+?)\(telecode:[^)]*\)\s+"  # 车次、起止站，telecode 那段不要
    r"(\d{2}:\d{2})\s*->\s*(\d{2}:\d{2})\s+历时：(\d{1,2}:\d{2})",  # 发车、到达、历时
    re.MULTILINE,  # 多行模式，^ 匹配每行开头
)  # 正则写完了


_SEAT_RE = re.compile(r"^-\s*([^:：]+)[:：]\s*(\S+)\s+([\d.]+)元", re.MULTILINE)  # 认一行座位：座位名、余票、票价


_SEAT_ORDER = ("二等座", "硬座", "一等座", "硬卧", "软卧", "无座")  # 展示座位的优先顺序，二等座优先


_TICKET_LIMIT = 15  # 一段最多留这么多趟车


def raw_ticket_row_count(raw: Any) -> int:
    """统计 MCP 原文中看起来像车次记录的行数，用于区分“源头为空”和“解析丢失”。"""
    # 原始响应里也会出现 1461 这类纯数字普速车；即使严格解析器暂未接收，也要计入原始数，
    # 这样日志中的“原始 > 解析”才能暴露解析覆盖范围问题。
    return len(re.findall(r"(?m)^[A-Z]?\d{1,5}\s+", mcp_text(raw)))


def mcp_text(raw: Any) -> str:  # 把 MCP 返回统一成一段文字
    """把 MCP 工具的返回变成一段文字。全项目解析 MCP 结果都先过这一步

    MCP 协议本身是 JSON，但工具"返回的内容"是服务端自己写的文字，
    langchain-mcp-adapters 交给我们时还包了一层内容块列表：[{'type': 'text', 'text': '…'}]。
    这里把每块的 text 拼起来；万一拿到的是 (content, artifact) 两项，只取前一项
    """
    if isinstance(raw, tuple) and raw:  # 工具协程可能返回 (content, artifact)
        raw = raw[0]  # 只要 content
    if isinstance(raw, list):  # 也可能是内容块列表
        return "\n".join(  # 把每一块的文字连起来
            # 块可能是字典，也可能是对象
            str(b.get("text") or "") if isinstance(b, dict) else str(getattr(b, "text", b) or "")
            for b in raw  # 每一块
        )  # 连接写完了
    return str(raw or "")  # 其他情况直接转成字符串


def parse_ticket_rows(raw: Any) -> list[dict]:  # 解析 12306 的车次文本
    """解析 12306 返回的原文：每趟车一条（车次、起止站、时刻、历时、各席别票价）"""
    text = mcp_text(raw)  # 先统一成文字
    rows: list[dict] = []  # 结果放这
    hits = list(_TRAIN_ROW_RE.finditer(text))  # 找出所有车次行的位置
    for i, m in enumerate(hits):  # 一趟趟处理
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)  # 这趟车的座位范围：到下一趟开始为止
        seats = {  # 解析这趟车的所有座位
            s.group(1).strip(): (s.group(2).strip(), float(s.group(3)))  # 座位名 → (余票, 票价)
            for s in _SEAT_RE.finditer(text[m.end():end])  # 只在这趟车的范围里找
        }  # 字典写完了
        rows.append({  # 记下这趟车
            "code": m.group(1), "from": m.group(2).strip(), "to": m.group(3).strip(),  # 车次和起止站
            "dep": m.group(4), "arr": m.group(5), "dur": m.group(6), "seats": seats,  # 发车、到达、历时、座位
        })  # 这一趟写完了
    return rows  # 交回所有酒店


# ===== 查航班要用的机场码表和结果解析 =====
# searchFlightsByDepArr 的 dep/arr 一定要传机场码：传 dep=BJS 返回"暂无数据"，传 dep=PEK 才有结果。
# 所以不能和票价工具共用城市码。表里没有的城市不走直查
_CITY_AIRPORT = {
    "北京": "PEK", "上海": "SHA", "广州": "CAN", "深圳": "SZX", "成都": "CTU",  # 这一行放：北京、上海、广州、深圳、成都
    "杭州": "HGH", "武汉": "WUH", "西安": "XIY", "南京": "NKG", "重庆": "CKG",  # 这一行放：杭州、武汉、西安、南京、重庆
    "长沙": "CSX", "厦门": "XMN", "福州": "FOC", "青岛": "TAO", "昆明": "KMG",  # 这一行放：长沙、厦门、福州、青岛、昆明
    "天津": "TSN", "郑州": "CGO", "哈尔滨": "HRB", "沈阳": "SHE", "大连": "DLC",  # 这一行放：天津、郑州、哈尔滨、沈阳、大连
    "三亚": "SYX", "海口": "HAK", "桂林": "KWL", "贵阳": "KWE", "南宁": "NNG",  # 这一行放：三亚、海口、桂林、贵阳、南宁
    "丽江": "LJG", "大理": "DLU", "西双版纳": "JHG", "张家界": "DYG", "拉萨": "LXA",  # 这一行放：丽江、大理、西双版纳、张家界、拉萨
    "乌鲁木齐": "URC", "喀什": "KHG", "敦煌": "DNH", "呼和浩特": "HET", "银川": "INC",  # 这一行放：乌鲁木齐、喀什、敦煌、呼和浩特、银川
    "西宁": "XNN", "兰州": "LHW", "太原": "TYN", "大同": "DAT", "石家庄": "SJW",  # 这一行放：西宁、兰州、太原、大同、石家庄
    "秦皇岛": "BPE", "济南": "TNA", "烟台": "YNT", "威海": "WEH", "临沂": "LYI",  # 这一行放：秦皇岛、济南、烟台、威海、临沂
    "潍坊": "WEF", "合肥": "HFE", "黄山": "TXN", "南昌": "KHN", "赣州": "KOW",  # 这一行放：潍坊、合肥、黄山、南昌、赣州
    "温州": "WNZ", "宁波": "NGB", "舟山": "HSN", "台州": "HYN", "义乌": "YIW",  # 这一行放：温州、宁波、舟山、台州、义乌
    "无锡": "WUX", "常州": "CZX", "南通": "NTG", "扬州": "YTY", "徐州": "XUZ",  # 这一行放：无锡、常州、南通、扬州、徐州
    "珠海": "ZUH", "佛山": "FUO", "惠州": "HUZ", "汕头": "SWA", "梅州": "MXZ",  # 这一行放：珠海、佛山、惠州、汕头、梅州
    "湛江": "ZHA", "北海": "BHY", "泉州": "JJN", "武夷山": "WUS", "洛阳": "LYA",  # 这一行放：湛江、北海、泉州、武夷山、洛阳
    "宜昌": "YIH", "衡阳": "HNY", "怀化": "HJJ", "九寨沟": "JZH", "绵阳": "MIG",  # 这一行放：宜昌、衡阳、怀化、九寨沟、绵阳
    "长春": "CGQ", "延吉": "YNJ", "包头": "BAV", "鄂尔多斯": "DSN",  # 这一行放：长春、延吉、包头、鄂尔多斯
}  # 字典写完了


# 票价工具（getFlightPriceByCities）要的是城市码，和上面的机场码不是一回事：
#   北京城市码 BJS、机场码 PEK；上海城市码 SHA（刚好同名）、机场码 SHA 和 PVG。
#   两张表分开放，混着用的话票价一个都查不到
_CITY_IATA = {
    "北京": "BJS", "上海": "SHA", "广州": "CAN", "深圳": "SZX", "成都": "CTU",  # 这一行放：北京、上海、广州、深圳、成都
    "杭州": "HGH", "武汉": "WUH", "西安": "SIA", "南京": "NKG", "重庆": "CKG",  # 这一行放：杭州、武汉、西安、南京、重庆
    "长沙": "CSX", "厦门": "XMN", "福州": "FOC", "青岛": "TAO", "昆明": "KMG",  # 这一行放：长沙、厦门、福州、青岛、昆明
    "天津": "TSN", "郑州": "CGO", "哈尔滨": "HRB", "沈阳": "SHE", "大连": "DLC",  # 这一行放：天津、郑州、哈尔滨、沈阳、大连
    "海口": "HAK", "三亚": "SYX", "贵阳": "KWE", "济南": "TNA", "合肥": "HFE",  # 这一行放：海口、三亚、贵阳、济南、合肥
    "南昌": "KHN", "南宁": "NNG", "太原": "TYN", "兰州": "LHW", "乌鲁木齐": "URC",  # 这一行放：南昌、南宁、太原、兰州、乌鲁木齐
}  # 字典写完了


# 票价的合理范围：低于 80 元多半是燃油费、机建费这种零头，高于 20000 多半是里程或积分，
# 两头都不要，免得把不是票价的数字当成票价显示在卡片上
_PRICE_MIN, _PRICE_MAX = 80.0, 20000.0


def _sane_price(value: Any) -> float:  # 价格是否在合理范围，不合理按 0 算
    """取出票价，再看在不在合理范围里；不合理或者转不出来一律返回 0（调用方当作"价格未知"）"""
    try:  # 可能转不了数字
        num = float(value)  # 转成小数
    except (TypeError, ValueError):  # 转不了
        return 0.0  # 算没价格
    return num if _PRICE_MIN <= num <= _PRICE_MAX else 0.0  # 超出范围也算没价格


def _variflight_data(text: str) -> list[dict]:  # 飞常准的返回是"一段话 + Python 字典"，把字典抠出来
    """飞常准两个接口的返回都是"一句前缀 + Python 字典的文字"（单引号，不是 JSON）：
      searchFlightsByDepArr   → "Flight search results: {'code': 200, 'message': 'Success', 'data': [...]}"
      getFlightPriceByCities  → "Flight prices: {'code': 200, 'message': 'Success', 'data': [...]}"
    json.loads 解析不了，从第一个 { 开始用 ast.literal_eval；code 不是 200、没有 data 都返回空列表
    """
    start = text.find("{")  # 找字典开始的位置
    if start == -1:  # 没有字典
        return []  # 返回空列表
    try:  # 可能解析失败
        obj = ast.literal_eval(text[start:])  # 按 Python 字面量解析，不是 JSON
    except (ValueError, SyntaxError):  # 解析失败
        return []  # 返回空列表
    # 格式不对或业务码不是 200
    if not isinstance(obj, dict) or obj.get("code") != 200 or not isinstance(obj.get("data"), list):
        return []  # 返回空列表
    return [rec for rec in obj["data"] if isinstance(rec, dict)]  # 只留字典类型的记录


def parse_flight_rows(raw: Any) -> list[dict]:  # 解析航班时刻表
    """解析航班时刻（searchFlightsByDepArr）：每班一条，按起飞时间排好

    时刻表里没有票价（样本里 70 多个字段，一个和价格有关的都没有），票价要另外问 getFlightPriceByCities，
    见 parse_flight_prices。没有航班号或计划起飞时间的那条跳过
    """
    rows: dict[tuple, dict] = {}  # 按(航班号, 起飞时间)去重
    for rec in _variflight_data(mcp_text(raw)):  # 每条记录
        code = str(rec.get("FlightNo") or "").strip()  # 航班号
        dep_at = str(rec.get("FlightDeptimePlanDate") or "")       # "2026-11-12 17:00:00"
        if not code or len(dep_at) < 16:  # 没航班号或时间不完整
            continue  # 跳过
        row = {  # 整理成统一字段
            # 航班号和航空公司，去掉"有限公司"
            "code": code, "airline": re.sub(r"(股份)?有限公司$", "", str(rec.get("FlightCompany") or "")),
            # 起降机场
            "from": str(rec.get("FlightDepAirport") or ""), "to": str(rec.get("FlightArrAirport") or ""),
            "date": dep_at[:10], "dep": dep_at[11:16],  # 日期和起飞时间，从时间串里切
            "arr": str(rec.get("FlightArrtimePlanDate") or "")[11:16],  # 到达时间
            # 航站楼和准点率
            "terminal": str(rec.get("FlightHTerminal") or ""), "ontime": str(rec.get("OntimeRate") or ""),
            # 经停和航班状态
            "stop": str(rec.get("StopCity") or ""), "state": str(rec.get("FlightState") or ""),
        }  # 这一条写完了
        rows.setdefault((code, row["dep"]), row)       # 同一个航班号、同一个起飞时间只留一条
    return sorted(rows.values(), key=lambda r: r["dep"])  # 按起飞时间排好交回


def parse_flight_prices(raw: Any) -> tuple[dict[str, float], float]:  # 解析票价：每个航班的经济舱最低价
    """解析票价（getFlightPriceByCities）→ (按航班号的经济舱最低价, 这条航线的最低价)

    每班的价格按舱位放在 cabins 里：[{'cabinclass': 'C', 'price': 2660}, {'cabinclass': 'Y', 'price': 570}]。
    只认经济舱（cabinclass='Y'），没有经济舱价格就空着，不拿公务舱的价格凑数。
    lowest 是整条航线的最低价，不能拿它当成每一班的价格挨个填上，那就是编了。
    解析不出来返回 ({}, 0.0)，调用方当作"价格未知"
    """
    by_flight: dict[str, float] = {}  # 航班号 → 最低价
    for rec in _variflight_data(mcp_text(raw)):  # 每条记录
        no = str(rec.get("flightno") or "").strip().upper()  # 航班号，统一大写
        econ = [_sane_price(c.get("price")) for c in (rec.get("cabins") or [])  # 取经济舱的价格，不合理的按 0
                if isinstance(c, dict) and str(c.get("cabinclass") or "").upper() == "Y"]  # Y 舱就是经济舱
        econ = [p for p in econ if p]  # 去掉没价格的
        if no and econ:  # 有航班号也有价格
            by_flight[no] = min(by_flight.get(no, min(econ)), min(econ))  # 同一航班有多条，留最低的
    return by_flight, (min(by_flight.values()) if by_flight else 0.0)  # 同时返回航线最低价，当参考


# getFlightPriceByCities 的参数名（_tools.json 里录下的 schema：dep_city / arr_city / dep_date，三个都必填）。
# 以前按关键词猜参数名（"带 arr 的算到达、带 dep 的算出发"），猜法写了两份（这里和航班卡片），现在只认这一套
FLIGHT_PRICE_PARAMS = ("dep_city", "arr_city", "dep_date")


def flight_price_args(tool: Any, date: str, dep_city: str, arr_city: str) -> dict | None:  # 按工具的参数说明拼票价查询参数
    """拼票价查询的参数。传进来的是城市码（北京 BJS），不是机场码（北京 PEK）

    工具声明的参数和上面那三个对不上（服务端改了接口）就返回 None：调用方跳过票价、记一条警告，
    不拿猜出来的参数去调。直查通道、快速通道、航班卡片都调这里
    """
    # 取参数说明
    schema = tool.args_schema if isinstance(getattr(tool, "args_schema", None), dict) else {}
    if not set(FLIGHT_PRICE_PARAMS) <= set(schema.get("properties") or {}):  # 参数名对不上
        return None  # 别乱传，返回 None
    return dict(zip(FLIGHT_PRICE_PARAMS, (dep_city, arr_city, date)))  # 配成参数字典


# ===== 多段自驾要用的高德驾车结果解析 =====
# maps_direction_driving 的 origin/destination 要"经度,纬度"，表里有的城市用这里的中心坐标；
# 没有的城市就直接传城市名试试（高德不认就算查询失败、这一段为空，不编坐标）
_CITY_COORD = {
    "北京": "116.407,39.904", "上海": "121.474,31.230", "广州": "113.264,23.129",  # 这一行放：北京、上海、广州
    "深圳": "114.057,22.543", "成都": "104.066,30.572", "杭州": "120.155,30.274",  # 这一行放：深圳、成都、杭州
    "武汉": "114.305,30.593", "西安": "108.940,34.341", "南京": "118.796,32.060",  # 这一行放：武汉、西安、南京
    "重庆": "106.551,29.563", "长沙": "112.938,28.228", "厦门": "118.089,24.479",  # 这一行放：重庆、长沙、厦门
    "福州": "119.296,26.074", "青岛": "120.383,36.067", "昆明": "102.833,24.880",  # 这一行放：福州、青岛、昆明
    "天津": "117.190,39.125", "郑州": "113.625,34.746", "哈尔滨": "126.535,45.803",  # 这一行放：天津、郑州、哈尔滨
    "沈阳": "123.431,41.805", "大连": "121.615,38.914", "海口": "110.199,20.044",  # 这一行放：沈阳、大连、海口
    "三亚": "109.508,18.247", "贵阳": "106.630,26.647", "济南": "117.121,36.651",  # 这一行放：三亚、贵阳、济南
    "合肥": "117.227,31.821", "南昌": "115.858,28.682", "南宁": "108.366,22.817",  # 这一行放：合肥、南昌、南宁
    "太原": "112.549,37.857", "兰州": "103.834,36.061", "乌鲁木齐": "87.617,43.793",  # 这一行放：太原、兰州、乌鲁木齐
    "呼和浩特": "111.749,40.842", "石家庄": "114.514,38.042", "银川": "106.231,38.487",  # 这一行放：呼和浩特、石家庄、银川
    "西宁": "101.778,36.617", "拉萨": "91.140,29.645", "苏州": "120.585,31.299",  # 这一行放：西宁、拉萨、苏州
    "无锡": "120.312,31.491", "宁波": "121.550,29.875", "温州": "120.699,27.994",  # 这一行放：无锡、宁波、温州
    "珠海": "113.577,22.271", "桂林": "110.290,25.274", "丽江": "100.230,26.872",  # 这一行放：珠海、桂林、丽江
    "张家界": "110.479,29.117", "敦煌": "94.662,40.142",  # 这一行放：张家界、敦煌
}  # 字典写完了


_DRIVING_SUMMARY_LIMIT = 3   # 路段说明最多取前 3 条，免得太长


def _to_float(value: Any) -> float | None:  # 安全地转小数
    """转成数字：高德给的距离、耗时都是字符串（"126006"）；转不了返回 None（不编）"""
    if value is None or value == "":  # 空的
        return None  # 返回 None
    try:  # 可能转不了
        return float(str(value).strip())  # 转小数
    except (TypeError, ValueError):  # 转不了
        return None  # 返回 None


def _seconds_to_hhmm(seconds: Any) -> str:  # 秒数转成 时:分
    """高德给的耗时是秒，转成 HH:mm；不合法或不是正数返回空字符串"""
    val = _to_float(seconds)  # 先转数字
    if val is None or val <= 0:  # 没有或不合法
        return ""  # 返回空串
    minutes = int(val) // 60  # 换算成分钟
    return f"{minutes // 60:02d}:{minutes % 60:02d}"  # 两位小时、两位分钟


def parse_driving_rows(raw: Any) -> dict:  # 解析高德的驾车路线
    """解析 maps_direction_driving 返回的第一条路线（高德默认策略，这里只读，不挑路线）

    真实返回是一段 JSON：{"origin": "...", "destination": "...", "paths": [{"distance": "126006",
    "duration": "6707", "steps": [{"instruction": "沿正义路向北行驶427米右转", ...}]}]}。
    取出 distance（米 → 公里）、duration（秒 → HH:mm）和前几条路段说明；距离和耗时都没有就返回 {}。

    这个 MCP 不返回过路费和红绿灯数（样本里 paths 只有 path/distance/duration/steps 四个字段），
    所以这里不出这两项。以前解析结果里有，但永远是 0，卡片上就成了"过路费 0 元"，等于替用户说了"不收费"
    """
    try:  # 可能不是 JSON
        data = json.loads(mcp_text(raw))  # 解析
    except (ValueError, TypeError):  # 解析失败
        return {}  # 返回空字典
    paths = data.get("paths") if isinstance(data, dict) else None  # 取路线列表
    # 高德默认第一条就是最优路线
    path = paths[0] if isinstance(paths, list) and paths and isinstance(paths[0], dict) else {}
    # 取距离和时长
    distance_m, duration_s = _to_float(path.get("distance")), _to_float(path.get("duration"))
    if distance_m is None and duration_s is None:  # 两样都没有
        return {}  # 算没查到
    out: dict = {}  # 结果放这
    if distance_m is not None:  # 有距离
        out["distance_km"] = round(distance_m / 1000.0, 1)  # 米换算成公里，留一位小数
    if duration_s is not None:  # 有时长
        out["duration_text"] = _seconds_to_hhmm(duration_s)  # 换算成 时:分
    # 每一步的文字说明
    steps = [str(st.get("instruction") or "").strip() for st in (path.get("steps") or []) if isinstance(st, dict)]
    summary = "；".join([x for x in steps if x][:_DRIVING_SUMMARY_LIMIT])[:120]  # 只取前几条，再限长
    if summary:  # 有说明
        out["summary"] = summary  # 放进结果
    return out  # 交回结果


# ===== 酒店（aigohotel searchHotels）=====
# 真实返回是 JSON：{"success": true, "code": 2000, "message": "酒店搜索成功", "nextPageToken": "...",
#   "hotelInformationList": [{"name": "...", "address": "...", "starRating": 3.0,
#     "price": {"hasPrice": true, "lowestPrice": 535.0, "message": "查价成功。2晚总价：1,070CNY（约535CNY/晚）"}, ...}]}
# lowestPrice 是每晚价，总价 = 每晚价 × 晚数（样本里 18 家逐家核对过，和 message 里写的总价一致）。
# 不要从 message 里抠数字：价格过千时写成"1,414"，按数字往前抠只能抠到"414"（快速通道以前就是这么错的）

def parse_hotel_rows(raw: Any) -> list[dict]:  # 解析酒店列表
    """解析酒店查询结果：每家一条 {name, address, star_rating, price_per_night}

    success 不是 true、没有列表都返回空列表（调用方改成给连锁品牌）。
    hasPrice 为 false 的门店 price_per_night 记 0，调用方当作"价格未知"
    """
    try:  # 可能不是 JSON
        data = json.loads(mcp_text(raw))  # 解析
    except (ValueError, TypeError):  # 解析失败
        return []  # 返回空列表
    if not isinstance(data, dict) or data.get("success") is not True:  # 格式不对或接口说失败
        return []  # 返回空列表
    rows: list[dict] = []  # 结果放这
    for h in data.get("hotelInformationList") or []:  # 每家酒店
        if not isinstance(h, dict) or not str(h.get("name") or "").strip():  # 没有名字的不要
            continue  # 跳过
        price = h.get("price") if isinstance(h.get("price"), dict) else {}  # 取价格信息
        night = _to_float(price.get("lowestPrice")) if price.get("hasPrice") else None  # 有价才取最低价，没价就是 None
        rows.append({  # 记下这家酒店
            "name": str(h["name"]).strip(), "address": str(h.get("address") or "").strip(),  # 名字和地址
            # 星级和每晚价格，没有就是 0
            "star_rating": _to_float(h.get("starRating")) or 0.0, "price_per_night": night or 0.0,
        })  # 这一家写完了
    return rows  # 交回所有酒店
