"""天气数据的结构，以及把 MCP 返回的天气统一成字典

这个文件名是历史遗留：以前这里是一张目的地多 Agent 路由图，后来没人用就删了。
现在只剩天气直查和目的地步天气要用的两样：WeatherForecast 和 _normalize_weather_payload
"""
import json  # json：天气服务返回 JSON 文本

from pydantic import BaseModel, Field  # BaseModel 定结构；Field 配默认值


class WeatherCast(BaseModel):  # 一天的天气，字段名照高德的来
    """一天的预报（字段和高德的 casts 一样；缺字段就是空字符串，不报错，显示时留空）"""
    date: str = ""  # 日期
    dayweather: str = ""  # 白天天气
    nightweather: str = ""  # 夜间天气
    daytemp: str = ""  # 白天气温
    nighttemp: str = ""  # 夜间气温
    daywind: str = ""  # 风向
    daypower: str = ""  # 风力


class WeatherForecast(BaseModel):  # 一座城的预报
    """整个天气预报的结构（天气直查、目的地步的天气都用它）"""
    city: str = ""  # 城市
    reporttime: str = ""  # 预报发布时间
    casts: list[WeatherCast] = Field(default_factory=list)  # 逐日预报，默认空列表


def _normalize_weather_payload(raw) -> dict:  # 把工具返回统一成字典
    """把天气工具的返回变成字典

    天气服务是项目自己写的（mcp_core/servers/weather_server.py），每个出口都是 json.dumps，返回的就是一段 JSON 文字。
    MCP 交回来时外面包着内容块列表，所以先用 mcp_text 取出文字再解析。
    以前这里还在认"说明文字 + JSON 混在一起"和"本来就是字典"两种情况，我们自己的服务不会这样返回，删了。
    解析不了会抛异常，调用方（weather_reply._weather_casts）会接住，当作这座城没查到
    """
    from app.tools.mcp_parsers import mcp_text  # 放函数里 import
    data = json.loads(mcp_text(raw))  # 先统一成文字，再解析 JSON
    return data if isinstance(data, dict) else {}  # 只认字典，其余当没有