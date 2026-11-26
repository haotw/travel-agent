"""天气都由代码查：用户直接问天气时，代码查高德再拼成文字；目的地推荐那一步后面的天气也在这里生成，模型写的天气一律不用"""
import asyncio  # asyncio：几座城一起查
import re  # re：从状态里的多城目的地串里切城市
from datetime import date, timedelta  # 算日期窗口
from langchain_core.messages import HumanMessage  # 把问题包成模型认的消息
from app.core.events import make_event, ROLE_ASSISTANT  # 造事件帧
from app.core.intent import detect_intent  # 词表意图：判断问天气
from app.agents.handoffs.travel_agent import get_llm  # 取模型客户端
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.services.direct_query import _MONTH_DAY_RE, _cities_in, _parse_query_date  # 认日期和城市的工具，和直查通道共用
from app.services.itinerary_render import _push_rendered  # 按字速发送
from app.services.reply_cleaning import _strip_model_weather  # 删模型写的天气


_WEATHER_CITY_MAX = 3  # 最多列几座城的天气，城市太多会拖慢


def _state_cities(state: dict | None) -> list[str]:  # 原话没提城市时，从会话状态里取目的地
    """这次行程的目的地城市（selected_destination 优先，其次需求里的 destination）"""
    if not state:  # 没有状态
        return []  # 返回空
    dest = str(state.get("selected_destination") or ((state.get("user_requirement") or {}).get("destination") or ""))  # 多城用顿号连着
    return [c.strip() for c in re.split(r"[、,，/]", dest) if c.strip()][:_WEATHER_CITY_MAX]  # 切开、去空、最多几座


def _trip_window(state: dict | None) -> tuple[str, int]:  # 行程的出发日和天数
    """行程窗口：(出发日, 天数)；状态里没有就返回 ("", 0)"""
    req = (state or {}).get("user_requirement") or {}  # 需求
    start = str(req.get("departure_date") or "")[:10]  # 出发日（只取日期部分）
    try:  # 天数可能是脏数据
        days = int(req.get("travel_days") or 0)  # 天数
    except (TypeError, ValueError):  # 转不了
        days = 0  # 当没有
    return (start, days) if start and days > 0 else ("", 0)  # 两个都有才算有窗口


async def _weather_casts(tool, city: str, log_prefix: str) -> list | None:  # 查一座城的天气，失败返回 None
    """查一座城的天气预报：成功返回 casts（可能是空列表），失败返回 None，只记日志，不编

    天气直查和目的地步的天气都用它，空列表算不算失败由各自决定
    """
    # 放函数里 import
    from app.agents.routers.destination_router import WeatherForecast, _normalize_weather_payload
    try:  # 可能失败
        payload = _normalize_weather_payload(await tool.ainvoke({"city": city}))  # 调工具，统一成字典
        if payload.get("error"):  # 天气服务报错了
            raise RuntimeError(str(payload["error"]))  # 转成异常，走下面的 except
        return WeatherForecast.model_validate(payload).casts  # 校验结构，只取逐日预报
    except Exception as e:  # 查失败了
        app_logger.warning(f"{log_prefix}{city} | {type(e).__name__}: {e}")  # 记一条
        return None  # 返回 None，只影响这一座城

async def try_weather_query(content: str, stream=None, intent=None, state: dict | None = None) -> str | None:  # 问天气时走这里：代码查，模型不写数字
    """闲聊/中途问天气：代码直接查高德、拼成文字，不让模型转述

    问天气但没说哪座城，就先用会话状态里的目的地（"那几天天气怎么样"就是这种）；
    状态里也没有才追问。查失败了就老实说，不编；不是问天气的返回 None。
    state 是会话快照；有出发日和天数时，按行程窗口给那几天的天气。
    """
    intent = intent or detect_intent(content)  # 没传意图就算一次
    if not intent.weather_object:  # 不是问天气
        return None  # 不接管
    cities = _cities_in(content) or _state_cities(state)  # 先看原话，再看会话里的目的地
    if not cities:  # 两边都没有城市
        _ask = ("您想查哪座城市的天气？告诉我城市名就行，"  # 问用户哪座城
                "例如：「明天福州天气怎么样」。")  # 给个例子
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, _ask))  # 推给前端
        return _ask  # 把这句话交回
    try:  # 工具可能取不到
        from app.tools.mcp_tools import get_weather_tools  # 放函数里 import
        tools = await get_weather_tools()  # 取天气工具
        tool = next((t for t in tools if t.name == "get_weather_forecast"), None)  # 找查天气的工具
        if tool is None:  # 没有
            raise RuntimeError("天气工具未加载")  # 转成异常，走下面的 except
    except Exception as e:  # 工具没就绪
        app_logger.warning(f"[weather] 天气工具未就绪：{type(e).__name__}: {e}")  # 记一条
        # 照实告诉用户
        _fail_text = (f"抱歉，暂时没拿到 **{'、'.join(cities[:_WEATHER_CITY_MAX])}** 的天气数据，"
                      "请稍后再问，或换个更规范的城市名。")  # 给个办法
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, _fail_text))  # 推给前端
        return _fail_text  # 把这句话交回

    # 看用户问的是哪天：说了日期就只给那天，没说就用行程窗口（状态里有出发日+天数时）
    asked_day = _parse_query_date(content) if (
        intent.date_word or _MONTH_DAY_RE.search(content)) else ""  # 没提日期就是空
    blocks: list[str] = []  # 每座城的天气块
    failed: list[str] = []  # 没查到的城市
    picked_cities = cities[:_WEATHER_CITY_MAX]

    # 没说具体日期、但会话里知道行程日期：按行程那几天给（"那几天天气怎么样"就是这种）
    start, days = _trip_window(state)  # 行程窗口
    window_parts = await _weather_blocks(picked_cities, start, days) if (start and not asked_day) else []  # 有窗口才按窗口查
    if window_parts:  # 按行程窗口查到了
        for city, block in window_parts:  # 每座城一块
            text_block = f"**{city}** 天气（数据来源：高德天气）：\n{block}"  # 和下面的格式保持一致
            blocks.append(text_block)  # 存起来
            if stream is not None:  # 有事件流
                await _push_rendered(stream, ("\n\n" if len(blocks) > 1 else "") + text_block)  # 按字速推给前端
        got = {city for city, _ in window_parts}  # 查到的城市
        failed = [c for c in picked_cities if c not in got]  # 其余算没查到
    else:  # 没有行程窗口，或者窗口没查到：退回"未来几天"的查法
        # 几座城一起查（以前查完一座再查下一座，城市越多越慢），查完按城市原来的顺序一块块写
        # 几座城一起查，一座慢不会串行等
        results = await asyncio.gather(*(_weather_casts(tool, c, "[weather] 查询失败（不编造）：") for c in picked_cities))
        for city, casts in zip(picked_cities, results):  # 每座城配上结果
            if not casts:              # 查失败了、或者接口返回的预报是空的，都算这座城没查到
                failed.append(city)  # 记下这座城
                continue  # 看下一座
            note = ""  # 超出预报范围的说明，默认没有
            if asked_day:  # 用户问了具体日期
                picked = [c for c in casts if c.date == asked_day]  # 只留那一天
                if picked:  # 有
                    casts = picked  # 就显示那一天
                else:  # 没有
                    # 告诉用户超出范围
                    note = f"（**{asked_day}** 超出预报范围（仅支持未来 4 天），以下为近期天气）\n"
            lines = [f"- {c.date}：白天{c.dayweather}，气温{c.nighttemp}~{c.daytemp}°C，"  # 每天一行：天气、气温、风力
                     f"{c.daywind}风 {c.daypower} 级" for c in casts]  # 风向风力
            block = note + f"**{city}** 天气（数据来源：高德天气）：\n" + "\n".join(lines)  # 拼成这座城的天气块
            blocks.append(block)  # 存起来
            if stream is not None:  # 有事件流
                # 天气是一次查回来一整块的，整块推给前端就是"啪"一下出来；分成小段推，看起来才像在打字
                await _push_rendered(stream, ("\n\n" if len(blocks) > 1 else "") + block)
    if not blocks:  # 一个都没查到
        _fail_text = (f"抱歉，暂时没拿到 **{'、'.join(failed)}** 的天气数据，"  # 照实告诉用户
                      "请稍后再问，或换个更规范的城市名。")  # 给个办法
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, _fail_text))  # 推给前端
        return _fail_text  # 把这句话交回
    text = "\n\n".join(blocks)  # 拼起来
    if failed:  # 有没查到的城市
        _fail_note = f"（**{'、'.join(failed)}** 暂时没查到）"  # 说一声
        text += f"\n\n{_fail_note}"  # 加到最后
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, f"\n\n{_fail_note}"))  # 推给前端

    # 用户除了天气还问了别的：那部分交给模型补答，天气本身还是代码直接给
    if intent.extra_ask or (content.count("?") + content.count("？")) >= 2:
        extra = await _weather_extra_answer(content)  # 让模型只答和天气无关的部分
        if extra:  # 有内容
            text = f"{text}\n\n{extra}"  # 加到最后
            if stream is not None:  # 有事件流
                stream.push(make_event(ROLE_ASSISTANT, f"\n\n{extra}"))  # 推给前端
    return text  # 交回完整回复

async def _weather_extra_answer(content: str) -> str:  # 问题里还有别的事，才问模型
    """补答问题里"天气以外"的部分；没有别的问题、或者调用失败，返回空字符串（不影响天气那一段）"""
    prompt = (  # 提示词
        "用户问题里的天气部分已由系统用权威数据回答完毕。"  # 告诉模型天气已经答完了
        "请只回答其中**与天气无关**的其它诉求（如景点怎么玩、美食推荐、行程安排）；"  # 只答其它诉求
        # 不许再写天气；没有就回"无需补充"
        "不要再输出任何天气、气温、降雨相关内容。若没有其它诉求，只回复四个字：无需补充。\n\n"
        f"用户问题：{content}"  # 用户的问题
    )  # 提示词写完了
    try:  # 可能失败
        resp = await get_llm().ainvoke([HumanMessage(content=prompt)])  # 调模型
    except Exception as e:  # 失败了
        # 记一条，不影响天气段
        app_logger.warning(f"[weather] 补充回答失败（不影响天气段）：{type(e).__name__}: {e}")
        return ""  # 不补充
    text = _strip_model_weather(str(getattr(resp, "content", "") or "")).strip()  # 再删一遍模型写的天气
    if not text or (len(text) <= 12 and "无需补充" in text):  # 空的，或者只回了"无需补充"
        return ""  # 不补充
    return text  # 交回补充内容


# 目的地步用：拿到每座城的天气块
async def _weather_blocks(cities: list[str], start: str, days: int) -> list[tuple[str, str]]:
    """代码查行程那几天的天气，每座城一段：[(城市, 天气文字)]

    返回空列表表示没查到、或者没有能用的预报，不编天气。放在回复的哪里由 destination_reply.merge_city_weather 决定
    """
    cities = [c.strip() for c in cities if c.strip()][:_WEATHER_CITY_MAX]  # 去掉空的，最多几座
    if not cities:  # 没有城市
        return []  # 不写
    from app.tools.mcp_tools import get_weather_tools  # 放函数里 import

    try:   # MCP 全挂了的时候 get_tools 会报错；天气只是附带的一块，拿不到就不加，不能让整轮跟着失败
        # 找查天气的工具
        tool = next((t for t in await get_weather_tools() if t.name == "get_weather_forecast"), None)
    except Exception as e:  # 工具取不到
        # 记一条
        app_logger.warning(f"天气工具获取失败，本轮不追加天气（不编造）：{type(e).__name__}: {e}")
        tool = None  # 当没有
    if tool is None:  # 没有工具
        app_logger.warning("天气工具未加载，本轮不追加天气（不编造）")  # 记一条
        return []  # 不写，绝不编
    try:  # 出发日期可能写错
        begin = date.fromisoformat(start) if start else None  # 解析成日期
    except ValueError:  # 写错了
        begin = None  # 当没有
    end = begin + timedelta(days=days - 1) if (begin and days > 0) else None  # 算行程的最后一天
    # 这一步是在模型答完以后才查天气，用户一直在等；几座城互不影响，一起查，只等最慢的那一座
    parts: list[tuple[str, str]] = []
    # 几座城一起查
    results = await asyncio.gather(*(_weather_casts(tool, c, "天气渲染跳过 ") for c in cities))
    for city, casts in zip(cities, results):  # 每座城配上结果
        if casts is None:  # 没查到
            continue  # 跳过
        # 只留行程日期内的预报
        in_window = [c for c in casts if begin <= date.fromisoformat(c.date) <= end] if begin and end else []
        # 出发日超出了预报范围（4 天）时，只能给最近几天的天气。以前这种情况表头还写"出发日期前后（11-14至11-16）"，
        # 下面列的却是今天开始的 3 天，"超出范围"的提示也没出来，等于把今天的天气当成了行程那几天的天气
        casts = in_window or casts[:days if days > 0 else None]
        if not casts:  # 一天都没有
            continue  # 跳过
        if in_window:  # 预报覆盖到了行程日期
            # 开头这么写
            header = f"出发日期前后（{begin.isoformat()}至{end.isoformat()}）的天气概况如下："
            missing = days - len(casts)  # 差几天
            note = f"（后 {missing} 天超出可预报范围，临近出发再查）" if missing > 0 else ""  # 差的说明，临近出发再查
        else:  # 出发太远，超出预报范围
            header = f"未来 {len(casts)} 天天气概况如下："  # 开头这么写
            # 说明这是近期天气
            note = f"（出发日 {begin.isoformat()} 超出可预报范围，以上是近期天气，临近出发再查）" if begin and end else ""
        rows = [  # 每天一行
            # 日期、天气、气温
            f"- {c.date}：白天{c.dayweather}，气温{c.nighttemp}~{c.daytemp}°C" for c in casts
        ]  # 列表写完了
        parts.append((city, "\n".join([header] + rows + ([note] if note else []))))  # 拼成这座城的天气块
    return parts  # 交回每座城的天气块