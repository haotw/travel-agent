"""
按名字从 MCP 工具里挑出某一类（酒店、航班、高铁、驾车、天气、搜索、日期）

这些工具大多是给代码用的：卡片、直查通道、快速通道自己去调，拿到原文再解析（解析的函数在 mcp_parsers.py）。
真正交给模型的只有搜索和日期两个，在 step_config 里挑
"""
from typing import List  # 类型提示
from langchain_core.tools import BaseTool  # 工具的基类，给类型提示用
from app.mcp_core.client import get_mcp_client  # 取 MCP 管理器
from app.utils.logger import app_logger  # 全项目共用的日志对象


async def get_all_mcp_tools() -> List[BaseTool]:  # 取全部 MCP 工具
    """所有 MCP 服务的全部工具"""
    manager = await get_mcp_client()  # 取管理器
    tools = await manager.get_tools()  # 取工具
    app_logger.info(f"📦 获取了 {len(tools)} 个 MCP 工具")  # 记一条
    return tools  # 交回工具


async def _tools_matching(label: str, *keywords: str) -> List[BaseTool]:  # 按工具名里的关键词挑工具，下面几个函数都用它
    """工具名（转小写后）里含有任意一个关键词的，挑出来。下面几个 get_*_tools 只是换了关键词"""
    manager = await get_mcp_client()  # 取管理器
    # 工具名里带任一关键词就留下
    picked = [t for t in await manager.get_tools() if any(k in t.name.lower() for k in keywords)]
    app_logger.info(f"{label}: {[t.name for t in picked]}")  # 记下挑到了什么
    return picked  # 交回挑到的工具


async def get_hotel_tools() -> List[BaseTool]:  # 酒店工具
    """酒店搜索（find-hotels / aigohotel 的 searchHotels）

    不要高德的 maps_around_search：它是搜周边地点的，返回格式和真正的酒店数据不一样
    """
    return await _tools_matching("🏨 酒店工具", "find-hotels", "searchhotels")  # 按这两个关键词挑


async def get_flight_tools() -> List[BaseTool]:  # 航班工具
    """航班（飞常准 VariFlight）：searchFlightsByDepArr 查航班、getFlightPriceByCities 查票价等"""
    return await _tools_matching("✈️ 航班工具", "flight")  # 名字带 flight 的都是


async def get_train_tools() -> List[BaseTool]:  # 高铁工具
    """高铁、火车（12306）：返回原文，交给 parse_ticket_rows 解析"""
    return await _tools_matching("🚄 高铁工具", "train", "ticket", "railway")  # 12306 的工具名带这几个词


async def get_driving_tools() -> List[BaseTool]:  # 自驾工具
    """自驾路线（高德 maps_direction_driving）"""
    return await _tools_matching("🚗 自驾工具", "maps_direction_driving")  # 高德的驾车路线


async def get_weather_tools() -> List[BaseTool]:  # 天气工具
    """天气（自己写的 weather 服务里的 get_weather_forecast）"""
    return await _tools_matching("🌤️ 天气工具", "get_weather_forecast")  # 自建天气服务的工具


async def get_search_tools() -> List[BaseTool]:  # 搜索工具
    """旅游信息搜索（自己写的 search 服务里的 search_travel_info）"""
    return await _tools_matching("🔍 搜索工具", "search_travel_info")  # 自建搜索服务的工具


async def get_date_tools() -> List[BaseTool]:  # 日期工具
    """今天的日期（需求收集时把"明天""下周五"换算成具体日期用）"""
    return await _tools_matching("📅 日期工具", "get-current-date", "gettodaydate")  # 这两个工具都能查今天几号