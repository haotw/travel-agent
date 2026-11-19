"""行程的时间安排：去几座城、有几段交通、每段哪天走、每座城住几晚

这几件事全项目只在这里算。交通卡片、住宿卡片、预算、快速通道都从这里取，
这样车票日期和酒店晚数才不会互相对不上
"""

_CITY_DELIMS = "，,、"  # 多个城市可能用这几种符号隔开


def _split_cities(destination: str) -> list[str]:  # 把"北京、上海"这种文字拆成城市列表
    """把目的地字符串按逗号、顿号拆成城市列表（去掉空的和重复的，保持原来的顺序）"""
    if not destination:  # 没写目的地
        return []  # 返回空列表
    flat = destination  # 先复制一份，下面统一分隔符
    for ch in _CITY_DELIMS:  # 每种分隔符都处理
        flat = flat.replace(ch, " ")  # 统一换成空格
    out: list[str] = []  # 下面去重后的城市放这
    for city in flat.split():  # 按空白切开，挨个看
        if city not in out:  # 同一座城只留一次
            out.append(city)  # 加进结果，顺序不变
    return out  # 把城市列表交回去


def ordered_play_cities(departure: str, destination: str) -> list[str]:  # 算真正要玩的城市顺序：全项目只有这一份算法
    """要游玩、要住宿的城市，按顺序排好（去重）

    出发城市只有在目的地里也写了它的时候才算进来，而且排在最前面（表示先在本地玩）。
    例子：北京→上海 = [上海]；北京→天津、上海 = [天津, 上海]；北京→北京 = [北京]；
    北京→北京、天津 = [北京, 天津]
    """
    cities = _split_cities(destination)  # 先拆出目的地里的城市
    dep = (departure or "").strip()  # 出发地去掉首尾空白，防止 None
    ordered = (([dep] if dep and dep in cities else []) + cities)  # 目的地里也写了出发地，就把它排最前：先玩完再走
    out: list[str] = []  # 下面去重后的结果放这
    for c in ordered:  # 挨个看
        if c and c not in out:  # 不是空的、没加过才要
            out.append(c)  # 加进结果
    return out  # 把城市顺序交回去


# 多城串联每座城至少玩 2 天。全项目只认这一个数：目的地步的提醒、行程提交时的拦截都从这里取
_DAYS_PER_CITY = 2


def day_floor(departure: str, destination: str) -> tuple[list[str], int]:  # 算天数下限：一座城不限，多座城每座至少 2 天
    """多城行程的天数下限：返回 (要游玩的城市, 至少要几天)；只有一座城时下限是 0（不限制）

    以前这条规则写在提示词里让模型自己算，模型会把出发城市也算进去：
    北京出发去上海、天津 4 天，模型说"至少需要 6 天"，然后整轮只顾着劝用户加天数，城市介绍一句都没写
    """
    cities = ordered_play_cities(departure, destination)  # 先算出要玩哪些城市
    return cities, (len(cities) * _DAYS_PER_CITY if len(cities) > 1 else 0)  # 多城才有下限；单城返回 0，表示不卡天数


def day_shortage_text(city_count: int, need: int, days: int) -> str:  # 天数不够时给用户看的提示语，放一处，各处说法才一致
    """天数不够时给用户看的那句提醒（目的地步由代码加在回复最前面，不让模型自己写）"""
    # 先说选了几座城、至少要几天
    return (f"⚠️ 您选了 {city_count} 个目的地，按每座城至少 {_DAYS_PER_CITY} 天算，至少需要 {need} 天，"
            f"目前是 {days} 天。天数不够的话后面生成不了完整行程，"  # 再说现在几天、不够会怎样
            f"建议把天数调整到 {need} 天及以上，或者减少目的地。")  # 最后给办法：加天数或减目的地


def _build_legs(departure: str, cities: list[str]) -> list[tuple[str, str]]:  # 把出发地和城市串成一段段交通，比如 北京→天津→上海→北京
    """算出要坐的每一段交通：出发地→第一城、城与城之间、最后一城→回出发地

    路线是 [出发地] + 目的地们 + [出发地]，相邻两个城市不一样才算一段，
    所以"北京→北京"这种不算（本地游玩没有城际交通）。
    例子：北京→上海 = 2 段；北京→天津→上海 = 3 段；北京→北京 = 0 段；没填出发地就不加返程
    """
    if not cities:  # 没有城市就没有交通
        return []  # 返回空列表
    route = [departure] + cities + ([departure] if departure else [])  # 路线：出发地 + 各城市 + 回到出发地
    return [(a, b) for a, b in zip(route[:-1], route[1:]) if a != b]  # 相邻两个配成一段；起点终点相同的是本地，不算一段


def city_stay_days(departure: str, destination: str, days: int, city_stays=None) -> list[int]:
    """返回路线中每座城市占用的行程天数；合法的用户分配优先，否则沿用平均分配。

    这里再次做防御性校验，是为了兼容旧 checkpoint、普通文字对话和目的地被修改后的状态。
    请求表单本身还会在 schemas.message.TripForm 做严格校验。
    """
    cities = ordered_play_cities(departure, destination)
    if not cities or days <= 0:
        return []
    if city_stays:
        normalized: list[tuple[str, int]] = []
        try:
            for stay in city_stays:
                city = str(stay.get("city") if isinstance(stay, dict) else getattr(stay, "city")).strip()
                count = int(stay.get("days") if isinstance(stay, dict) else getattr(stay, "days"))
                normalized.append((city, count))
        except (AttributeError, TypeError, ValueError):
            normalized = []
        if ([city for city, _ in normalized] == cities
                and all(count >= 1 for _, count in normalized)
                and sum(count for _, count in normalized) == days):
            return [count for _, count in normalized]
    return _stay_nights(days, len(cities))


def booked_nights(days: int, stations: int, allocations: list[int] | None = None) -> list[int]:  # 每站实际要付几晚房费：最后一天不住，要扣掉
    """每座城实际订几晚：按 _stay_nights 分，最晚在返程当天退房（和 hotel_flow._stay_window、快速通道查酒店的算法一样）"""
    out, offset, last_out = [], 0, max(days - 1, 1)  # 结果列表、当前走到第几晚、最多住到第几晚
    # allocations 是用户指定或平均分配后的“每城占几天”；不合法时仍回退平均分配
    spans = allocations if (allocations and len(allocations) == stations
                              and all(n >= 1 for n in allocations) and sum(allocations) == days) \
        else _stay_nights(days, stations)
    for night in spans:  # 一站站换算成实际付费晚数
        out.append(max(min(offset + night, last_out) - offset, 0))  # 只算到离店前一晚为止，不能是负数
        offset += night  # 往后推这一站的晚数
    return out  # 每站要付的晚数交回去


# 算一间房的总房费；没查到价格就返回 None
def stay_cost_per_room(departure: str, destination: str, days: int, prices: dict | None,
                       city_stays=None) -> float | None:
    """一间房整趟的住宿费：每座城的每晚价 × 这座城实际住的晚数；没报价的城按有报价的城均价算；一家都没有返回 None

    以前预算按"各城每晚价的平均 × 总晚数"算：石家庄 118 元住 1 晚、沧州 142 元住 2 晚，
    住宿卡片上合计 402 元，预算表却写 390 元
    """
    known = {c: float(p) for c, p in (prices or {}).items() if float(p or 0) > 0}  # 只留价格大于 0 的城市，0 或空都算没查到
    if not known:  # 一个价都没有
        return None  # 不瞎估，返回 None
    avg = sum(known.values()) / len(known)  # 算已知城市的平均价，给没查到的城市兜底
    cities = ordered_play_cities(departure, destination)  # 城市顺序，和晚数一一对应
    allocations = city_stay_days(departure, destination, days, city_stays)
    # 每站房价乘晚数再加总，没查到的按均价算
    return sum(known.get(c, avg) * n
               for c, n in zip(cities, booked_nights(days, len(cities), allocations)))


def _stay_nights(days: int, stations: int) -> list[int]:  # 没有用户自定义时，把总天数平均分到每一站
    """每座城占几天：全程的晚数平均分给每座城，除不尽的余数给靠前的城，返程那天算在最后一座城

    返回的数加起来正好是总天数：第 i 座城排满这么多天，就坐车去下一座城。实际订几晚看 booked_nights，
    最后一座城返程当天退房，比这里少 1 晚。例子（占几天 → 住几晚）：
    4 天 2 城 [2, 2] → 2、1 晚；5 天 2 城 [2, 3] → 2、2 晚；6 天 3 城 [2, 2, 2] → 2、2、1 晚。

    平分的是晚数不是天数：首尾两天都只有半天，按天数分 5 天 2 城是 [3, 2]，前一座城住 3 晚、后一座只住 1 晚。
    以前第一座城固定 1 晚，加的天数全给后面的城：上海、天津玩 6 天，上海 1 晚、天津 4 晚。
    天数比城市还少时排不下，靠后的城可能分到 0，行程提交时会被多城天数下限拦下，这里不删城市
    """
    if stations <= 0 or days <= 0:  # 没有站或没有天数
        return []  # 返回空列表
    if stations == 1:  # 只有一站
        return [days]  # 整段都住这里
    per, rem = divmod(max(days - 1, 1), stations)  # 平均分：除了最后一天，per 是每站几晚，rem 是余几晚
    out = [per + (1 if i < rem else 0) for i in range(stations)]  # 余下的晚数从前往后每站多给 1 晚
    out[-1] += 1  # 最后一站把最后一天也算上
    return out  # 每站住几晚交回去


def _expected_legs(state) -> list[str]:  # 从状态算出这趟要有哪几段交通，比如 北京→上海
    """这趟行程应该有哪几段交通，比如 ["北京→上海", "上海→北京"]

    规则和 _build_legs 一样，返程那一段也算：北京→上海 = 2 段，北京→天津→上海 = 3 段，
    北京→北京 = 0 段。没填出发城市就返回空列表。
    "应该有几段"全项目只认这一个函数
    """
    departure = ((state.get("user_requirement") or {}).get("departure_city") or "").strip()  # 取出发城市，一路防 None
    if not departure:  # 不知道出发地就算不了
        return []  # 返回空列表
    cities = _split_cities(state.get("selected_destination") or "")  # 目的地拆成城市，这里只认已经选定的目的地
    return [f"{a}→{b}" for a, b in _build_legs(departure, cities)]  # 拼成"出发→到达"这种段名


def _leg_query_date(state: dict, legs: list, cursor: int) -> str:  # 算第几段交通该查哪天的票
    """第 cursor 段交通是哪一天坐

    多城行程不能每一段都按出发日去查（人不可能同一天又在重庆、又在北京、又在天津）。规则：
      1. 出发地→第一城：出发当天；
      2. 第 i-1 城→第 i 城：出发日 + 前面几座城住的晚数，也就是到下一座城的第一天；
      3. 最后一段回出发地：行程最后一天。
    每座城住几晚和酒店那边用的是同一个函数（_stay_nights），所以车票日期和酒店日期对得上
    """
    from datetime import date as _date, timedelta as _timedelta  # 放函数里 import，起别名防止和变量撞名
    req = state.get("user_requirement") or {}  # 取需求
    days = int(req.get("travel_days") or 0)  # 取总天数
    try:  # 出发日期可能写错，先兜着
        start = _date.fromisoformat(str(req.get("departure_date") or "")[:10])  # 只取前 10 位，解析成日期
    except Exception:  # 日期解析不了
        return ""  # 返回空字符串，表示算不出
    if days <= 0 or not legs:  # 没有天数或没有交通段
        return ""  # 同样算不出
    c = max(0, min(int(cursor), len(legs) - 1))  # 把段号夹在合法范围内，越界也不崩
    dep = str(req.get("departure_city") or "").strip()  # 出发城市
    dest = str(state.get("selected_destination") or "") or str(req.get("destination") or "")  # 优先用选定的目的地，没选就用需求里的
    # 返程那段单独判断：直接定在最后一天，不靠下面算出来的日期碰巧截断到最后一天
    if dep and c == len(legs) - 1 and str(legs[c]).rpartition("→")[2].strip() == dep:
        return (start + _timedelta(days=days - 1)).isoformat()  # 最后一段回到出发地，就是返程：最后一天坐
    # 城市顺序、每城晚数都和住宿那边一样算
    nodes = ordered_play_cities(dep, dest)
    nights = (city_stay_days(dep, dest, days, req.get("city_stays")) if nodes
              else _stay_nights(days, len(legs) + 1))  # 用户分配优先；算不出城市时按段数估
    # 出发城市也在目的地里时，第一站是在本地玩，每一段都要往后挪一站
    shift = 1 if (dep and dep in nodes and nodes[0] == dep) else 0
    offset = sum(nights[:min(c + shift, len(nights))]) if nights else 0  # 前面几站的晚数加起来，就是这一段要往后推几天
    return (start + _timedelta(days=min(offset, days - 1))).isoformat()  # 出发日加上天数，但不能超过最后一天


def clock_slot(hour: int) -> int:  # 把小时归到时段：0 上午、1 中午、2 下午、3 晚上
    """几点算哪个时段（0 上午、1 中
    午、2 下午、3 晚上）：11 点前上午、14 点前中午、18 点前下午，其余晚上"""
    return 0 if hour < 11 else 1 if hour < 14 else 2 if hour < 18 else 3  # 连写的三元表达式：从小到大挨个判断


def day_frames(state: dict) -> dict[int, list[dict]]:  # 算每个交通日的班次和时段，给行程提示词用
    """已确认的班次落在第几天、几点走、几点到：{第几天: [班次, …]}，同一天的按出发时刻排好

    每个班次 {code, from, to, dep, arr, dep_slot, arr_slot, rest}，dep/arr 是"18:04"这样的文字，rest 是席别票价。
    哪天坐用 _leg_query_date（和查票、订酒店同一套算法），几点走几点到从 leg_selections 的车次文字里取
    （"G31 18:04-22:58 二等座626元"，高铁、航班卡片和快速通道写的都是这个格式）。
    认不出时刻的段（自驾、没查到班次）不放进来：代码不知道几点走，这一天照旧按原来的规则处理。
    交通段同时带完整的 departure_at / arrival_at（东八区 ISO 8601）。跨夜班次会同时放进出发日和
    到达日的 frame，后续时空校验不再靠 HH:MM 字符串猜“次日”。
    """
    import re  # 放函数里用，只有这里要正则
    from datetime import date, datetime, timedelta, timezone  # 日期时间类型
    req = state.get("user_requirement") or {}  # 取需求
    try:  # 出发日期可能写错，先兜着
        start = date.fromisoformat(str(req.get("departure_date") or "")[:10])  # 只取前 10 位，解析成日期
    except ValueError:  # 解析不了
        return {}  # 返回空字典，表示没有交通日信息
    picked = state.get("leg_selections") or {}  # 卡片上选的班次，段名 → 班次文字
    legs = _expected_legs(state)  # 这趟有哪几段
    out: dict[int, list[dict]] = {}  # 结果：第几天 → 这天的班次列表
    for i, leg in enumerate(legs):  # 一段一段看，i 是段号
        # 从班次文字里抠车次、出发时间、到达时间
        m = re.match(r"^\s*([A-Z0-9]{1,2}\d{1,5})\s+(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*(.*)$",
                     str(picked.get(leg) or ""))  # 文字取自选好的班次，没选就是空串
        day = _leg_query_date(state, legs, i)  # 这一段是哪天坐
        if not m or not day:  # 没选好或算不出日期
            continue  # 跳过这段
        dh, dm, ah, am = (int(m.group(k)) for k in (2, 3, 4, 5))  # 把四个时间数字都转成整数
        frm, _, to = leg.partition("→")  # 段名拆成出发地和到达地
        zone = timezone(timedelta(hours=8))  # 当前项目的国内交通统一按北京时间
        dep_at = datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=zone).replace(hour=dh, minute=dm)
        arr_at = dep_at.replace(hour=ah, minute=am)
        if (ah, am) < (dh, dm):  # 到达钟点早于出发钟点，说明跨到次日
            arr_at += timedelta(days=1)
        base = {
            # 车次、起止站、发车和到达时刻，统一成两位数格式
            "segment_id": f"s{i + 1}", "code": m.group(1), "from": frm, "to": to,
            "dep": f"{dh:02d}:{dm:02d}", "arr": f"{ah:02d}:{am:02d}",
            "departure_at": dep_at.isoformat(), "arrival_at": arr_at.isoformat(),
            "dep_slot": clock_slot(dh), "arr_slot": clock_slot(ah),
            "rest": m.group(6).strip(),  # 车次后面剩下的文字，比如座位和票价
        }
        frame_date = dep_at.date()
        while frame_date <= arr_at.date():  # 跨夜时出发日、到达日都需要知道人在路上
            day_no = (frame_date - start).days + 1
            if 1 <= day_no <= int(req.get("travel_days") or 0):
                out.setdefault(day_no, []).append({**base, "frame_date": frame_date.isoformat()})
            frame_date += timedelta(days=1)
    for v in out.values():  # 每一天的班次
        v.sort(key=lambda x: x["departure_at"])  # 按完整出发时间排序
    return out  # 交回每天的班次
