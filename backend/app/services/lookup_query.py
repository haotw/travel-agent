"""单项信息查询：问某地有什么酒店 / 美食 / 景点，代码查网页搜索后直出

以前这些问题落到闲聊通道，由模型凭记忆回答——酒店名、餐厅、价格都可能是编的。
这里和天气通道一个套路：能用代码查的就不让模型写，答案必须带来源。

v1 只接 search_travel_info（Tavily 网页搜索），因为：
- 美食/景点/攻略本来就没有权威结构化接口，网页搜索比模型记忆靠谱；
- 酒店实时房态要入住日期，等 P0-2b 再接 searchHotels（见 hotel_flow 的调用参数）。
"""
from datetime import datetime  # 查询时间，给用户一个"这答案是什么时候查的"
import json  # 解析搜索工具返回的 JSON 文本
import re  # 从状态里的多城目的地串切城市

from app.core.events import make_event, ROLE_ASSISTANT  # 推给前端的事件
from app.core.intent import detect_intent  # 词表意图：判断问的是酒店/美食/景点
from app.services.direct_query import _cities_in  # 和天气/直查共用一张城市表
from app.services.itinerary_render import _push_rendered  # 按字速推给前端
from app.utils.logger import app_logger  # 全项目共用的日志对象

_MAX_RESULTS = 4  # 最多列几条来源，多了刷屏
_LABELS = {"hotel": "酒店住宿", "food": "美食", "attraction": "景点"}  # 给人看的类别名
_SUFFIX = {  # 拼搜索词用的后缀
    "hotel": "住宿区域 推荐 性价比",
    "food": "本地美食 推荐 餐厅",
    "attraction": "必去景点 攻略",
}
_ASK = {
    "hotel": "您想了解哪座城市的酒店？告诉我城市名就行，例如「杭州酒店推荐」。",
    "food": "您想了解哪座城市的美食？告诉我城市名就行，例如「杭州美食推荐」。",
    "attraction": "您想了解哪座城市的景点？告诉我城市名就行，例如「杭州景点推荐」。",
}


def _state_cities(state: dict | None) -> list[str]:  # 原话没提城市时，从会话状态里取
    """这次行程的目的地城市（selected_destination 优先，其次需求里的 destination）"""
    if not state:  # 没有状态
        return []  # 返回空
    dest = str(state.get("selected_destination") or ((state.get("user_requirement") or {}).get("destination") or ""))  # 多城用顿号连着
    return [c.strip() for c in re.split(r"[、,，/]", dest) if c.strip()]  # 切开、去空


def _raw_text(raw) -> str:  # 把 MCP 工具的返回统一成文字
    """search_travel_info 正常返回 JSON 字符串；也兼容 content 内容块"""
    if isinstance(raw, str):  # 已经是字符串
        return raw
    if isinstance(raw, list):  # 内容块列表
        parts = []
        for item in raw:
            if isinstance(item, dict):  # {"type":"text","text":"..."}
                parts.append(str(item.get("text") or ""))
            else:  # 已经是文字
                parts.append(str(getattr(item, "text", "") or item))
        return "\n".join(p for p in parts if p)
    return str(raw or "")  # 其它情况直接字符串化


def _render(kind: str, city: str, payload: dict) -> str:  # 把搜索结果拼成给用户看的文字
    """摘要 + 来源列表 + 来源说明；没有任何结果返回空字符串"""
    answer = str(payload.get("answer") or "").strip()  # Tavily 给的摘要
    results = payload.get("results") or []  # 明细
    lines: list[str] = []  # 结果放这
    if answer:  # 有摘要
        lines.append(answer[:500])  # 摘要太长截断
    for item in results[:_MAX_RESULTS]:  # 最多几条
        title = str(item.get("title") or "").strip()  # 标题
        url = str(item.get("url") or "").strip()  # 来源地址
        if not title and not url:  # 空的跳过
            continue
        lines.append(f"- {title or '来源'}：{url}" if url else f"- {title}")  # 标题 + 链接
    if not lines:  # 什么都没搜到
        return ""  # 交给调用方说"没查到"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")  # 查询时间
    tail = (f"（来源：Tavily 网页搜索，查询于 {stamp}；"  # 来源说明
            + ("房态与价格以预订平台为准，要按行程日期查实时房价，告诉我入住日期即可。" if kind == "hotel"  # 酒店加一句免责
               else "网页内容仅供参考，出行前请再核实营业时间和价格。")  # 其它也提醒核实
            + "）")
    return f"**{city} · {_LABELS[kind]}**\n\n" + "\n".join(lines) + f"\n\n{tail}"  # 拼成完整回复


async def try_lookup_query(  # 单项信息查询入口
    content: str, stream=None, state: dict | None = None,
) -> str | None:
    """问酒店/美食/景点时：代码查网页搜索，拼成带来源的文字；不是这类问题返回 None

    没提城市时先用会话里的目的地；都没有才追问。查不到就如实说，不编。
    """
    intent = detect_intent(content)  # 词表意图
    kind = intent.lookup_object  # hotel / food / attraction
    if not kind:  # 不是这类问题
        return None  # 不接管
    cities = _cities_in(content) or _state_cities(state)  # 先看原话，再看会话
    if not cities:  # 都没有城市
        text = _ASK[kind]  # 追问哪座城市
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 交回
    city = cities[0]  # 先只查第一座城（多城问法很少见，别一次打太多接口）
    query = f"{city} {_SUFFIX[kind]}"  # 搜索词

    try:  # 工具可能没加载
        from app.tools.mcp_tools import get_search_tools  # 放函数里 import
        tools = await get_search_tools()  # 取搜索工具
        tool = next((t for t in tools if t.name == "search_travel_info"), None)  # 找网页搜索
        if tool is None:  # 没有
            raise RuntimeError("搜索工具未加载")  # 走下面的降级
    except Exception as exc:  # 工具就绪不了
        app_logger.warning(f"[lookup] 搜索工具未就绪：{type(exc).__name__}: {exc}")  # 记一条
        text = f"抱歉，暂时查不到 **{city}** 的{_LABELS[kind]}信息，请稍后再问。"  # 如实说
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 交回

    try:  # 查询可能超时
        raw = await tool.ainvoke({"query": query, "max_results": _MAX_RESULTS + 2})  # 多要两条，渲染时再截
    except Exception as exc:  # 查询失败
        app_logger.warning(f"[lookup] 查询失败：{type(exc).__name__}: {exc}")  # 记一条
        text = f"抱歉，**{city}** 的{_LABELS[kind]}这次没查到，稍后再问或换个说法都行。"  # 如实说
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 交回

    try:  # 工具返回的可能是 JSON 文本
        payload = json.loads(_raw_text(raw))  # 解析
    except (json.JSONDecodeError, TypeError):  # 不是合法 JSON
        payload = {"answer": _raw_text(raw)[:500]}  # 当纯文本摘要用
    if payload.get("error"):  # 搜索服务自己报错
        app_logger.warning(f"[lookup] 搜索服务报错：{payload.get('error')}")  # 记一条
        text = f"抱歉，**{city}** 的{_LABELS[kind]}这次没查到，稍后再问或换个说法都行。"  # 如实说
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 交回

    text = _render(kind, city, payload)  # 拼成回复
    if not text:  # 一条结果都没有
        text = (f"没有搜到 **{city}** 的{_LABELS[kind]}信息。可以换个说法，"  # 给个办法
                "比如加上「必去」「本地人常去」这类词，或者直接告诉我你更看重什么。")  # 具体一点
        if stream is not None:  # 有事件流
            stream.push(make_event(ROLE_ASSISTANT, text))  # 推给前端
        return text  # 交回

    if stream is not None:  # 有事件流
        await _push_rendered(stream, text)  # 按字速推给前端
    app_logger.info(f"[lookup] 已按网页搜索回答：{city} {_LABELS[kind]}（{len(payload.get('results') or [])} 条来源）")  # 记一条
    return text  # 交回
