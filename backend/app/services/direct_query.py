"""直查通道：用户单独问一趟车、一班飞机（"明天福州到深圳的高铁"）时，不进状态机，代码直接查 12306 或航班，拼成表格

缺出发地、目的地时最多追问两轮（问到的信息先存在 _PENDING_QUERY 里）
"""
import asyncio  # asyncio：航班和票价一起查
import re  # re：抠日期
from datetime import date  # 判断查询日期有没有过去
from app.core.events import make_event, ROLE_ASSISTANT  # 造事件帧
from app.core.intent import detect_intent  # 词表意图：判断是不是单查一趟车
from app.core.text_norm import normalize  # 英文/拼音/错别字先归一，城市才认得出来
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.tools.mcp_parsers import _SEAT_ORDER as _TICKET_SEAT_ORDER  # 座位展示顺序，和解析器共用一份
from app.core.intent import DAY_OFFSET as _DAY_OFFSET  # 明天、后天这些词表，和意图模块共用一份


# 车次表每段最多列几趟（表是代码拼的，不经过模型）
_TICKET_SEG_LIMIT = 10


# 高铁、动车的车次开头字母（G 高铁 / C 城际 / D 动车），用来把混进来的普速车剔掉
_HS_PREFIX = ("G", "C", "D")


def _row_seat_label(row: dict) -> str:  # 给一趟车挑一个座位来显示
    """一趟车的票价文字：从各席别里按常用程度挑一个"""
    seats = row.get("seats") or {}  # 这趟车的所有座位
    for k in _TICKET_SEAT_ORDER:  # 按优先顺序看
        if k in seats:  # 有这种座位
            status, price = seats[k]  # 取余票和票价
            return f"{k} {status} {price:g}元"  # 拼成"二等座 有票 667元"
    return "票价未返回"  # 一个都没有


def _rows_to_seg(rows: list, seg: dict | None = None) -> dict:  # 把车次列表整理成 车次 → 一行数据
    """把一次查询的车次整理成 {车次: (发车, 车次, 到达, 历时, 票价文字)}

    同一个车次只留发车最早的那条；传了 seg 的话，按同样的规则合并进去
    """
    seg = {} if seg is None else seg  # 没传就新建一个字典
    for r in rows:  # 每趟车
        prev = seg.get(r["code"])  # 这个车次之前有没有记过
        # 同一个车次只留发车最早的那条（直查和交通步用的是同一个去重办法）
        if prev and prev[0] <= r["dep"]:
            continue  # 跳过
        seg[r["code"]] = (r["dep"], r["code"], r["arr"], r["dur"], _row_seat_label(r))  # 记下发车、车次、到达、历时、座位
    return seg  # 交回去


def _hs_only(seg: dict) -> dict:  # 有高铁动车就只显示这些，全是普速才显示普速
    """这一段里有 G/C/D 开头的车，就把混进来的普速（K/T/Z/纯数字）剔掉；整段只有普速就原样保留"""
    if any(v[1][:1] in _HS_PREFIX for v in seg.values()):  # 有 G、C、D 开头的车次
        return {k: v for k, v in seg.items() if v[1][:1] in _HS_PREFIX}  # 只留这些
    return seg  # 一趟都没有就全留着


def _render_ticket_table(segs: dict, header: str, tail: str) -> str:  # 把班次拼成 Markdown 表格，由代码写，不经过模型
    """把"每段 → 车次"拼成 Markdown 表格（先剔掉混进来的普速）；没数据返回空字符串"""
    segs = {k: _hs_only(v) for k, v in segs.items()}  # 每段都过滤一遍
    if not segs:  # 一段都没有
        return ""  # 不写
    lines = ["\n\n---\n", header]  # 表格开头
    total = 0  # 数一共多少趟
    for (frm, to), seg in segs.items():  # 每一段
        items = sorted(seg.values())[:_TICKET_SEG_LIMIT]  # 按发车时间排序，只取前几趟
        lines.append(f"\n### {frm} → {to}\n\n")  # 这段的小标题
        lines.append("| 车次 | 出发→到达 | 历时 | 票价 |\n|---|---|---|---|\n")  # 表头
        for dep, code, arr, dur, seat in items:  # 每趟一行
            lines.append(f"| {code} | {dep}→{arr} | {dur} | {seat} |\n")  # 写一行
        total += len(items)  # 累计趟数
    lines.append(tail)  # 表格结尾
    # 记一条
    app_logger.info(f"✅ 直出真实班次清单：{len(segs)} 段 / {total} 趟（表外车次均视为编造）")
    return "".join(lines)  # 拼成完整文字



_FLIGHT_LIMIT = 10  # 航班表最多列几班


def _render_flight_table(rows: list[dict]) -> str:  # 把航班拼成 Markdown 表格
    """把航班拼成表格：只放真正解析出来的航班，不让模型编"""
    if not rows:  # 没有航班
        return ""  # 不写
    lines = [  # 表格开头
        "\n\n---\n",  # 分隔线
        "**以下为系统直出的实时航班（每班以本表为准，表外航班为无效信息）**\n", "\n",  # 说明
        "| 航班 | 出发→到达 | 航司 | 准点率 | 航站楼 | 价格 |\n|---|---|---|---|---|---|\n"  # 表头
    ]  # 开头写完了
    for r in rows[:_FLIGHT_LIMIT]:  # 只取前几班
        stop = f"（经停{r['stop']}）" if r.get("stop") else ""  # 有经停就写上
        # 只用按航班号对上的真实票价，对不上就显示占位符
        price = f"{r['price']:.0f}元" if r.get("price") else "—"
        lines.append(  # 写一行
            f"| {r['code']}{stop} | {r['dep']}→{r['arr']} | {r['airline'][:8]} | "  # 航班、时刻、航司
            f"{r['ontime'] or '—'} | {r['terminal'] or '—'} | {price} |\n"  # 准点率、航站楼、价格
        )  # 这一行写完了
    lines.append("\n以上为实时航班时刻，票价与余座以航空公司官方渠道为准。\n")  # 结尾说明
    app_logger.info(f"✅ 直出真实航班清单：{len(rows)} 班（表外航班均视为编造）")  # 记一条
    return "".join(lines)  # 拼成完整文字


async def _flight_table(frm: str, to: str, day: str) -> str:  # 查航班：时刻表和票价两个接口一起查
    """航班直查：城市 → 机场码 → 调 VariFlight 工具 → 代码拼表格。没数据返回空字符串，不编航班"""
    # 放函数里 import
    from app.tools.mcp_parsers import _CITY_AIRPORT, _CITY_IATA, flight_price_args, parse_flight_prices, parse_flight_rows
    from app.tools.mcp_tools import get_flight_tools  # 放函数里 import
    # 时刻表用机场码，票价接口用城市码，两套码不能混着用
    dep, arr = _CITY_AIRPORT.get(frm), _CITY_AIRPORT.get(to)
    if not dep or not arr:  # 不认识的机场
        return ""  # 查不了

    tools = await get_flight_tools()  # 取航班工具
    tool = next((t for t in tools if t.name.lower() == "searchflightsbydeparr"), None)  # 找时刻表工具
    if tool is None:  # 没有
        return ""  # 查不了

    ptool = next((t for t in tools if t.name.lower() == "getflightpricebycities"), None)  # 找票价工具
    cdep, carr = _CITY_IATA.get(frm), _CITY_IATA.get(to)  # 票价要用城市码

    async def _prices() -> str:  # 查票价，失败也不影响时刻表
        """单独查票价；票价查失败只是价格那一列空着，航班照样显示"""
        if ptool is None or not (cdep and carr):  # 没工具或没城市码
            # 记一条
            app_logger.info(f"[直查] 航班票价跳过：ptool={bool(ptool)} 城市码={cdep}/{carr}")
            return ""  # 价格留空
        try:  # 查时刻表可能失败
            args = flight_price_args(ptool, day, cdep, carr)  # 按工具的参数说明拼参数
            if args is None:  # 参数对不上
                # 记一条
                app_logger.warning(f"[直查] 票价工具参数和录的样本对不上（{ptool.name}），本次价格留空")
                return ""  # 价格留空
            return await ptool.ainvoke(args)  # 调票价工具
        except Exception:  # 查失败了
            app_logger.warning("[直查] 航班票价查询失败，本次表内价格留空", exc_info=True)  # 记一条
            return ""  # 价格留空

    try:  # 查时刻表可能失败
        raw, price_raw = await asyncio.gather(  # 两个一起查，省时间
            tool.ainvoke({"date": day, "dep": dep, "arr": arr}), _prices())  # 时刻表要航班日期和机场码
    except Exception:  # 查失败了
        app_logger.warning("[直查] 航班查询失败", exc_info=True)  # 记一条
        return ""  # 返回空，调用方会退到高铁

    rows = parse_flight_rows(raw)  # 解析时刻表
    # 按航班号对票价；整条航线的最低价不能当成某一班的价格
    by_flight = parse_flight_prices(price_raw)[0] if price_raw else {}
    for r in rows:  # 每个航班
        # 时刻表不带票价，价格只看票价接口；对不上的班次记 0，表里显示"价格待定"
        r["price"] = float(by_flight.get(str(r.get("code", "")).upper()) or 0)
    return _render_flight_table(rows) if rows else ""  # 有航班才拼表格


# 直查时缺出发地、目的地或日期：先记下已经问到的，最多再追问 _PENDING_TTL 轮，过了就不管了
_PENDING_QUERY: dict[str, dict] = {}


_PENDING_TTL = 2  # 最多等用户补 2 轮


# 这条记录只有同一个会话下次发消息时才会清掉，用户问一半就走的会一直留在内存里，所以给个总数上限
_PENDING_MAX = 1000


def has_pending_ticket_query(conversation_id: str) -> bool:
    """这个会话有没有在等用户补出发地/日期（上一轮追问过）

    分流时用它：用户下一句只回"杭州"，光看这句话是闲聊，其实是在回答直查的追问。
    """
    return bool(_PENDING_QUERY.get(conversation_id or ""))


def _cities_in(text: str) -> list[str]:  # 找出这句话提到的城市，按出现顺序
    """按在原文里出现的顺序，取出文字里提到的城市名"""
    text = normalize(str(text or ""))  # 先归一：shanghai → 上海、苏洲 → 苏州
    try:  # 城市表可能导入失败
        from app.data.cities import CITY_PROVINCE  # 放函数里 import，用到才加载
        return sorted({n for n in CITY_PROVINCE if n in text}, key=text.index)  # 集合去重，再按出现位置排序
    except Exception:  # 出错了
        return []  # 返回空列表


_MONTH_DAY_RE = re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]")  # 认"5月1日"这种写法


def _fill_slots(slot: dict, text: str, intent) -> None:  # 把这句话里的信息填进查询槽位
    """把这次问到的信息填进去；已经有的不覆盖，一次给全了出发地和目的地就直接覆盖"""
    pair = _parse_city_pair(text)  # 先试"从哪到哪"
    if pair:  # 认出来了
        slot["frm"], slot["to"] = pair  # 两个都填上
    else:  # 没认出
        cities = _cities_in(text)  # 找提到的城市
        if cities:  # 有城市
            city = cities[0]  # 只看第一座
            if "出发" in text or f"从{city}" in text:  # 带"出发"或"从"
                slot["frm"] = city  # 填出发地
            elif not slot.get("to"):  # 还没到达地
                slot["to"] = city  # 填到达地
            elif not slot.get("frm"):  # 还没出发地
                slot["frm"] = city  # 填出发地
    if intent.date_word or _MONTH_DAY_RE.search(text) or _FULL_DATE_RE.search(text):  # 提到了日期
        slot["date"] = _parse_query_date(text)  # 解析出日期
    if intent.flight_object:  # 提到航班
        slot["kind"] = "flight"  # 按航班查
    elif intent.train_object:  # 提到车票
        slot["kind"] = "train"  # 按高铁查


def _missing_slot_text(slot: dict) -> str:  # 缺信息时问用户的话
    """按还缺什么，返回一句固定的追问（不调模型）"""
    kind = "航班" if slot.get("kind") == "flight" else "班次"  # 航班还是高铁
    frm, to = slot.get("frm"), slot.get("to")  # 取出发地和到达地
    if frm and not to:  # 只有出发地
        # 问到达地
        return f"好的，从 **{frm}** 出发。您要到哪个城市？告诉我目的地（和日期）我就直接查{kind}。"
    if to and not frm:  # 只有到达地
        # 问出发地
        return f"好的，到 **{to}**。您从哪个城市出发？告诉我出发地（和日期）我就直接查{kind}。"
    return (f"您是想查{kind}吗？只要给我**出发地、到达地和日期**就行，"  # 都没有，一起问
            f"例如：「查明天福州到深圳的高铁」。")  # 给个例子


def _parse_city_pair(text: str) -> tuple[str, str] | None:  # 从一句话里认出发地和到达地
    """认出发地和目的地：先在城市库里找，不够再用正则找"X到Y"
    """
    names = _cities_in(text)  # 先找城市表里的城市
    if len(names) >= 2:  # 至少两座
        return names[0], names[1]  # 前两座就是出发地和到达地
    # 认不出就退回宽松的正则
    m = re.search(r"([\u4e00-\u9fa5]{2,4})\s*(?:到|去|往|至|→)\s*([\u4e00-\u9fa5]{2,4})", text)
    return (m.group(1), m.group(2)) if m else None  # 匹配到就返回两个，否则 None


def _parse_query_date(text: str) -> str:  # 把日期词换成标准日期
    """认查询日期：完整日期 > 月日 > 明天后天这种词，都没有就用今天"""
    from datetime import date as _date, timedelta as _td  # 起别名，防止和变量撞名
    today = _date.today()  # 今天
    # 先认带年份的完整日期。以前没这一步，"2026-11-20" 会被下面那个月日的正则截成 "26-11"，
    # 月份不对就跳过了，最后悄悄按今天去查，用户拿到的是今天的班次
    m = _FULL_DATE_RE.search(text)
    if m:  # 写了完整日期
        try:  # 日期可能不合法
            return _date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()  # 转成标准格式
        except ValueError:  # 不合法
            pass  # 接着试别的写法
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text) or re.search(  # 再认"5月1日"或"5-1"
        r"(\d{1,2})\s*[-/]\s*(\d{1,2})", text  # 第二种写法
    )  # 查找写完了
    if m:  # 认出来了
        try:  # 日期可能不合法
            picked = _date(today.year, int(m.group(1)), int(m.group(2)))  # 先按今年算
            # 只说了月日、今年的这一天又已经过了，用户说的多半是明年。不往后推一年的话会拼出一个过去的日期，
            # 查票时会被拒掉，最后提示成"没有余票"，很误导人
            if picked < today:
                picked = picked.replace(year=today.year + 1)  # 改成明年
            return picked.isoformat()  # 转成标准格式
        except ValueError:  # 不合法
            pass  # 接着试别的写法
    for word, off in _DAY_OFFSET:  # 明天、后天这些词
        if word in text:  # 命中了
            return (today + _td(days=off)).isoformat()  # 今天加上偏移
    return today.isoformat()  # 都没有就按今天


async def try_direct_ticket_query(content: str, stream=None,  # 直查通道：单问一趟车，代码查完直接回，不进状态机
                                  conversation_id: str = "") -> str | None:  # 接着写上面的内容
    """像是单独问一趟车、一班飞机的，就直接查好、拼成表格返回

    四个条件都满足才走：1. 提到了车票或航班，还有查询的动词或日期词；2. 没有规划行程的词；
    3. 认得出出发地和目的地；4. 对应的工具已经加载了。有一条不满足就返回 None，交给原来的流程
    """
    intent = detect_intent(content)  # 先算意图
    slot = _PENDING_QUERY.get(conversation_id or "")  # 这个会话有没有待补的查询

    # 还在等用户补充信息，但用户这句话说的是规划行程的事，就不查了，清掉
    if slot and intent.planning_noise:
        _PENDING_QUERY.pop(conversation_id or "", None)  # 取消待补
        slot = None  # 清空槽位

    if not slot and not intent.looks_like_query:  # 没有待补，也不像在查票
        app_logger.info(f"[direct] 门禁①②未命中，交回原通道：{content[:30]}")  # 记一条
        return None  # 返回 None，交回原通道

    slot = slot or {"kind": "flight" if intent.flight_object else "train"}  # 有待补就接着用，否则新建一个
    _fill_slots(slot, content, intent)  # 把这句话的信息填进去

    # 出发地或目的地还没有：接着追问；问的轮数超了就不走直查了
    if not (slot.get("frm") and slot.get("to")):
        slot["turns"] = slot.get("turns", 0) + 1  # 记下问了第几轮
        if conversation_id and slot["turns"] <= _PENDING_TTL:  # 还没超过 2 轮
            # 满了，而且是新会话
            if conversation_id not in _PENDING_QUERY and len(_PENDING_QUERY) >= _PENDING_MAX:
                _PENDING_QUERY.pop(next(iter(_PENDING_QUERY)))      # 满了先丢掉最早的一条
            _PENDING_QUERY[conversation_id] = slot  # 记下来，等用户补
            app_logger.info(f"[direct] 槽位待补（第 {slot['turns']} 轮）：{slot}")  # 记一条
        else:  # 问够了
            _PENDING_QUERY.pop(conversation_id or "", None)  # 不再记
            return None  # 交回原通道
        text = _missing_slot_text(slot)  # 生成要问的话
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 返回文字

    # 需要的信息都齐了，清掉这条待查记录
    _PENDING_QUERY.pop(conversation_id or "", None)
    frm, to, day = slot["frm"], slot["to"], slot.get("date") or _parse_query_date(content)  # 取出发地、到达地、日期

    def _emit(text: str) -> str:  # 小函数：推给前端并返回
        """往前端推事件都走这里，每个出口都调它，免得哪个分支漏推"""
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 返回文字

    # 带年份的完整日期可能已经过去了（只说月日的会自动推到明年）。这里要先拦住，
    # 不然 12306 拒掉以后，用户看到的是"没有查到可用班次"，以为是没票
    if day < date.today().isoformat():
        # 过去的日期查不了，直接告诉用户
        return _emit(f"**{day}** 已经过去了，只能查今天及以后的{'航班' if intent.flight_object else '班次'}，换个日期再问我就行。")

    _note = ""  # 查不到航班时的说明，默认没有
    # 查航班；没有直飞的话自动改查同一天的高铁
    if intent.flight_object:
        if stream is not None:  # 有事件流
            # 先推一句等待提示
            stream.push(make_event(ROLE_ASSISTANT, f"✈️ 正在为您查询 {frm} → {to} 的航班，请稍候…\n"))
        _ftable = await _flight_table(frm, to, day)  # 查航班表
        if _ftable:  # 查到了
            # 记一条
            app_logger.info(f"✅ 直查通道（航班）：{day} {frm}→{to}（代码渲染，未走状态机）")
            return _emit(f"为您查询到 **{day}** {frm} → {to} 的航班：{_ftable}")  # 把表格发给用户
        # 没查到，先说一声
        _note = (f"未查询到 **{day}** {frm} → {to} 的直飞航班（航班数据源该航线暂无直飞班次），"
                 "为您附上同期高铁班次供参考：\n\n")  # 再附上高铁

    # 查高铁
    try:
        from app.tools.mcp_tools import get_train_tools  # 放函数里 import
        from app.tools.mcp_parsers import parse_ticket_rows  # 放函数里 import
        tools = await get_train_tools()  # 取高铁工具
    except Exception as exc:  # 工具取不到
        # 记一条
        app_logger.warning(f"[直查] 12306 工具获取失败，本次不走直查：{type(exc).__name__}: {exc}")
        return None  # 交回原通道

    tool = next((t for t in tools if t.name.lower() == "get-tickets"), None)  # 找查票工具
    if tool is None:  # 没有
        return None  # 交回原通道

    if stream is not None:  # 有事件流
        # 先推一句等待提示
        stream.push(make_event(ROLE_ASSISTANT, f"🚄 正在为您查询 {frm} → {to} 的高铁班次，请稍候…\n"))
    try:  # 可能失败
        raw = await tool.ainvoke({"date": day, "fromStation": frm, "toStation": to})  # 查票
    except Exception:  # 查失败了
        app_logger.warning("[直查] 12306 班次查询失败", exc_info=True)  # 记一条
        # 照实告诉用户
        return _emit(_note + f"抱歉，**{day} {frm} → {to}** 的实时班次查询失败，请稍后重试或换一站查询。")

    rows = parse_ticket_rows(raw)  # 解析车次
    if not rows:  # 一趟都没有
        # 照实告诉用户，不编
        return _emit(_note + f"没有查到 **{day} {frm} → {to}** 的可用班次（12306 未返回余票数据），"
                             "您可以换一个日期或邻近车站再试。")  # 给个办法

    table = _render_ticket_table(  # 拼表格
        {(rows[0]["from"], rows[0]["to"]): _rows_to_seg(rows)},  # 起止站取第一趟的
        header="**以下为 12306 实时班次（数据来源：12306，余票与票价随时变动）**\n",  # 表头说明
        tail="\n以上为查询结果，如需预订请在 12306 官方渠道下单。\n",  # 结尾说明
    )  # 参数写完了
    if not table:  # 拼不出来
        return None  # 交回原通道

    # 记一条
    app_logger.info(f"✅ 直查通道：{day} {frm}→{to} 共 {len(rows)} 趟（代码渲染，未走状态机）")
    return _emit(_note + f"为您查询到 **{day}** {frm} → {to} 的班次：{table}")  # 把表格发给用户


def _query_fallback_text(content: str, intent) -> str:  # 直查没接住时的兜底提示
    """闲聊里看出用户想查交通、但信息不全（缺日期、缺出发地或目的地）时，回的一句固定的话

    不调模型、不编数据，只问用户还缺什么，不去查
    """
    kind = "航班" if (intent.flight_object and not intent.train_object) else "班次"  # 航班还是班次
    pair = _parse_city_pair(content)  # 认得出城市吗
    if pair:  # 认得出
        frm, to = pair  # 取出来
        # 城市对认出来了，只是少了日期：问用户哪天走
        return (f"您是想查 **{frm} → {to}** 的{kind}吗？"
                f"告诉我日期我就直接给您真实数据，例如「明天」或「10月1日」。")  # 文字接上一行（相邻字符串 Python 会自动拼起来）
    return (f"您是想查{kind}吗？我可以直接查 12306 的实时班次与航班时刻，"  # 认不出就问全部信息
            f"只要给我**出发地、到达地和日期**就行，例如：「查明天福州到深圳的高铁」。")  # 给个例子


# 带年份的完整日期：2026-11-20 / 2026/11/20 / 2026.11.20 / 2026年11月20日
_FULL_DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")