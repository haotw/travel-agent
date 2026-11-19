"""用代码把行程和预算表拼成文字，再把整段文字分小段发给前端

模型只交结构化的逐日安排（submit_itinerary_body_tool），正文和预算表里的每个数字都是这里用代码拼出来的
"""
import re  # re：从条目里抠车次的起止站
import asyncio  # asyncio：控制发送节奏
from app.core.events import make_event, ROLE_ASSISTANT  # 造事件帧
from app.core.event_stream import EventStream  # 事件流
from app.config import settings  # 打字速度从配置里拿
from app.utils.logger import app_logger  # 全项目共用的日志对象


# 四个时段的英文键和中文名
_SLOT_RENDER = (("morning", "上午"), ("noon", "中午"), ("afternoon", "下午"), ("evening", "晚上"))


_INVITE_TAIL = "\n\n如需调整（天数/预算/目的地等），直接告诉我即可。"  # 正文最后那句邀请语


def _item_text(value) -> str:
    """渲染新 Activity；历史字符串仍原样显示。"""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    start, end = str(value.get("start_time") or "").strip(), str(value.get("end_time") or "").strip()
    clock = f"{start}-{end}" if start and end and start != end else start
    title, content = str(value.get("title") or "").strip(), str(value.get("content") or "").strip()
    if title and title not in content:
        content = f"「{title}」{content}"
    return " ".join(x for x in (clock, content or title) if x).strip()


def _render_confirmed_block(transport_legs: list | None, hotels: list | None) -> str:  # 拼"已确认的交通与住宿"这一块
    """"已确认的交通与住宿"那一块（内容来自状态里的 selected_transport_legs / selected_hotels）

    两样都是空的就整块不写：本地游玩没有交通、或者酒店没选上时，不硬凑
    """
    legs = [str(x).strip() for x in (transport_legs or []) if str(x).strip()]  # 整理交通文字，去掉空的
    stays = [str(x).strip() for x in (hotels or []) if str(x).strip()]  # 整理住宿文字，去掉空的
    if not legs and not stays:  # 两样都没有
        return ""  # 这一块就不写
    out = ["### 已确认的交通与住宿\n"]  # 小标题
    if legs:  # 有交通
        out.append("\n- **交通**\n")  # 写交通标题
        out.extend(f"  - {t}\n" for t in legs)  # 每段一行
    if stays:  # 有住宿
        out.append("\n- **住宿**\n")  # 写住宿标题
        out.extend(f"  - {h}\n" for h in stays)  # 每站一行
    return "".join(out)  # 拼起来


def _render_itinerary_body(  # 代码拼行程正文：数字全来自状态，模型一个都没碰
    days: list, budget: dict, req: dict,  # 逐日行程、预算、需求
    transport_legs: list | None = None, hotels: list | None = None,  # 已确认的交通和住宿
    leg_prices: dict | None = None,  # 各段票价
) -> str:  # 返回拼好的正文
    """逐日行程 → 正文 + 预算表（全是代码拼的，数字不来自模型）

    transport_legs / hotels：状态里已经选好的交通和住宿（selected_transport_legs / selected_hotels）。
    leg_prices：每段的票价，决定交通费那一项写"各段票价"还是"估算"；不传就按原来的写法
    """
    if not days:  # 没有行程
        return ""  # 不写
    confirmed = _render_confirmed_block(transport_legs, hotels)  # 先拼已确认的那一块
    lines = [confirmed + "\n", "### 详细行程\n"] if confirmed else ["### 详细行程\n"]  # 有就放最前面，再接"详细行程"

    for d in days:  # 一天天拼
        city = str(d.get("city") or "").strip()  # 兼容旧数据
        if d.get("day_type") == "transfer":
            city = f"{d.get('origin_city', '')}→{d.get('destination_city', '')}".strip("→")
        elif not city:
            activity_cities = [str(x.get("city") or "") for k, _ in _SLOT_RENDER
                               for x in (d.get(k) or []) if isinstance(x, dict) and x.get("city")]
            city = next(iter(activity_cities), "")
        lines.append(f"\n#### Day {d.get('day')}{' ' + city if city else ''}\n")  # 每天一个小标题
        for key, label in _SLOT_RENDER:  # 四个时段
            items = [_item_text(x) for x in (d.get(key) or [])]
            items = [x for x in items if x]
            if not items:        # 最后一天返程之后的时段是空的，标题也不写
                continue  # 这一轮到此为止，跳到下一轮
            lines.append(f"\n- **{label}**\n")  # 时段标题
            lines.extend(f"  - {it}\n" for it in items)  # 每条一行
        # 当天小贴士
        tips = [str(x).strip() for x in (d.get("tips") or []) if str(x).strip()]
        if tips:  # 有小贴士
            lines.append("\n- **小贴士**：\n")  # 小贴士标题
            lines.extend(f"  - {t}\n" for t in tips)  # 每条一行

    b = budget or {}  # 取预算
    if b.get("total"):  # 有总价才写预算表
        people = int(req.get("adult_count") or 0) + int(req.get("children_count") or 0) or 1  # 总人数，至少按 1 人算
        total = float(b.get("total") or 0)  # 总价
        per = total / people  # 人均
        # 和快速通道的 _build_budget 写法一样：表头写人数、晚数、间数、城市数，每一项后面括号里写怎么算的
        day_count = int(req.get("travel_days") or 0) or len(days) or 1
        nights = max(day_count - 1, 1)  # 住几晚
        rooms = max((people + 1) // 2, 1)      # ceil(people/2)：这样写就不用 import math
        city_count = len({str(x.get("city") or "").strip() for d in days for key, _ in _SLOT_RENDER
                          for x in (d.get(key) or []) if isinstance(x, dict) and x.get("type") != "transfer"
                          and str(x.get("city") or "").strip()}) or 1
        transport_cost = float(b.get("transport") or 0)  # 交通费
        accommodation_cost = float(b.get("accommodation") or 0)  # 住宿费
        food_cost = float(b.get("food") or 0)  # 餐饮费
        attractions_cost = float(b.get("attractions") or 0)  # 门票费
        misc_cost = float(b.get("misc") or 0)  # 杂费
        total_legs = len(transport_legs or [])  # 一共几段交通
        # 说明要和钱是怎么来的对上：有几段是真实票价就写几段，剩下的是估的。
        # 自驾、没拿到报价的航班都没有票价，这时还写"各段票价"，就把估算说成真实价格了
        priced = min(sum(1 for v in (leg_prices or {}).values() if float(v or 0) > 0), total_legs)
        if not total_legs:  # 没有交通段
            transport_detail = "本地游玩，无城际交通段"  # 照实写本地游玩
        elif leg_prices is None or priced == total_legs:  # 每段都有实时票价
            transport_detail = f"{total_legs} 段 × 各段票价"  # 写段数乘票价
        elif priced:  # 只有部分有票价
            # 照实写多少段是估的
            transport_detail = f"{priced}/{total_legs} 段实时票价，{total_legs - priced} 段按均价估算"
        else:  # 一段实时票价都没有
            transport_detail = f"{total_legs} 段暂无实时票价，按估算计入"  # 照实写是估算
        hotel_price = (accommodation_cost / (nights * rooms)) if nights * rooms else 0.0  # 反推每晚均价，只用于说明文字
        hotel_detail = (f"各城均价 {hotel_price:.0f} 元" if hotels  # 有实时房价的说法
                        else f"各城估算 {hotel_price:.0f} 元/晚（实时房价不可用）")  # 没有实时房价的说法
        bmax = req.get("budget_max")  # 取预算上限
        if isinstance(bmax, (int, float)) and bmax > 0:  # 有上限才比较
            # 给出结论
            verdict = "人均未超预算" if per <= bmax else "人均超预算（建议下调住宿档位或减天数）"
        else:  # 没填上限
            verdict = "未提供预算上限，仅作参考"  # 只作参考
        # 门票说明也要和金额对上：没有来源字段时（比如快速通道的预算）写估算的说法，
        #   不然模型传了真实票价时，金额按真实价算，说明却写"按 200元/人/天 估算"，前后矛盾
        ticket_note = (f"（实时票价合计 {attractions_cost / people:.0f} 元/人）"
                       # 真实票价和估算写法不同
                       if b.get("attractions_source") == "real" else "（按 200元/人/天 估算）")
        lines.append(  # 拼预算表
            # 总览：人数、晚数、房间、城市
            f"\n### 预算明细（{people} 人 / {nights} 晚 / {rooms} 间房 / {city_count} 城）\n"
            f"- **交通费用**：{transport_cost:.2f} 元"  # 交通费
            f"（人均 {transport_cost / people:.0f} 元，{transport_detail}）\n"  # 交通费的说明
            f"- **住宿费用**：{accommodation_cost:.2f} 元"  # 住宿费
            f"（{rooms} 间 × {nights} 晚 × {hotel_detail}）\n"  # 住宿费的说明
            f"- **餐饮费用**：{food_cost:.2f} 元（150元/人/天）\n"  # 餐饮费
            f"- **景点门票**：{attractions_cost:.2f} 元{ticket_note}\n"  # 门票费
            f"- **其他杂费**：{misc_cost:.2f} 元\n"  # 杂费
            f"**总计：{total:.2f} 元（{people} 人总价）｜人均：{per:.2f} 元**\n"  # 总价和人均
            f"预算结论：{verdict}\n"  # 预算结论
        )  # 预算表写完了
    else:  # 没有预算数据
        app_logger.warning("⚠️ 行程渲染时缺少预算数据，本轮不输出预算明细（避免编造数字）")  # 不写预算表，绝不编数字
    return "".join(lines).strip()  # 拼成完整正文


# 规划类的回复是整段算好以后才发的（要先清理、换卡片说明、补天气、拼行程），这里只决定"多快露出来"。
# 最早：每次 48 个字、隔 25 毫秒，一秒近 2000 字，看着是一下子蹦出来的。
# 后来：每 30 毫秒 6 个字，但整段压在 2.5 秒内——两三千字的行程一秒上千字，还是"刷"一下就完了。
# 现在：按字速发，默认每秒 80 字左右（和模型真流式差不多），再长的正文 RENDER_MAX_SECONDS 秒内发完。
#   代价：长行程从 2.5 秒变成最多 20 秒，这段时间里"行程清单"要等正文发完才开始生成
_RENDER_TICK = 0.04
_RENDER_CPS = settings.render_chars_per_second  # 每秒发多少字，配置里可调
_RENDER_MAX_SECONDS = settings.render_max_seconds  # 再长的正文最多发几秒


# 算每次发几个字、隔多久发一次
def render_plan(length: int, cps: float | None = None, max_seconds: float | None = None) -> tuple[int, float]:
    """一段 length 个字的正文怎么发：(每次发几个字, 每次隔几秒)。cps <= 0 表示不控速，一次发完"""
    cps = _RENDER_CPS if cps is None else cps  # 没传就用配置里的值
    max_seconds = _RENDER_MAX_SECONDS if max_seconds is None else max_seconds  # 没传就用配置里的值
    if cps <= 0 or length <= 0:  # 不控速
        return max(length, 1), 0.0  # 一次发完，不用等
    step = max(1, round(cps * _RENDER_TICK))  # 每个节拍发几个字
    if max_seconds > 0:  # 有最长时间限制
        step = max(step, -(-length // max(1, int(max_seconds / _RENDER_TICK))))  # 正文太长就加大步长，-(-a//b) 是向上取整的写法
    return step, _RENDER_TICK  # 交回步长和间隔


async def _push_rendered(stream: EventStream, text: str) -> None:  # 把正文按字速一小段一小段推给前端
    """把整段文字分成小段一点点发出去，看起来像在打字（节奏见上面的说明和 render_plan）"""
    step, delay = render_plan(len(text))  # 算步长和间隔
    for i in range(0, len(text), step):  # 按步长切开
        stream.push(make_event(ROLE_ASSISTANT, text[i:i + step]))  # 推一段
        if delay and i + step < len(text):  # 要等，而且不是最后一段
            await asyncio.sleep(delay)  # 等一下再推下一段
