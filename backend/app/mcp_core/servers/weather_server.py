"""
天气服务 MCP Server
使用高德天气 API 查询未来 4 天天气预报
"""
import os  # os：读 key
import json  # json：工具返回 JSON 文本
import httpx  # httpx：调高德接口
from dotenv import load_dotenv  # 把 .env 读进环境变量
from fastmcp import FastMCP  # 几行代码写一个 MCP 服务

load_dotenv()  # 子进程也要读 .env

# ============== FastMCP 实例 ==============
mcp = FastMCP("weather-service")  # 建一个 FastMCP 对象，存到 mcp

# ============== 高德 API 配置 ==============
AMAP_API_KEY = os.getenv("AMAP_API_KEY")  # 读环境变量 「AMAP_API_KEY」，存到 AMAP_API_KEY
AMAP_WEATHER_URL = "https://restapi.amap.com/v3/weather/weatherInfo"  # 高德天气接口地址
AMAP_GEO_URL = "https://restapi.amap.com/v3/geocode/geo"  # 城市名 → adcode


# ============== 辅助函数 ==============

async def _resolve_adcode(client: httpx.AsyncClient, city: str) -> str | None:  # 把城市名转成高德要的 adcode
    """高德地理编码：城市名 → adcode（行政区划编码）；解析失败返回 None"""
    res = await client.get(  # 调地理编码接口
        AMAP_GEO_URL,  # 接口地址
        params={"key": AMAP_API_KEY, "address": city}  # 带上 key 和城市名
    )  # 请求写完了
    data = res.json()  # 解析返回的 JSON
    if data.get("status") == "1" and data.get("geocodes"):  # 查成功了，而且有结果
        return data["geocodes"][0].get("adcode")  # 取第一个结果的 adcode
    return None  # 查不到


# ============== 工具定义 ==============

@mcp.tool()  # 注册成 MCP 工具，客户端才调得到
async def get_weather_forecast(city: str, date: str | None = None) -> str:  # 查天气工具，日期可以不传
    """
    查询城市未来天气预报。

    Args:
        city: 中文城市名，如 "福州"、"北京"、"杭州"；
              区分模糊地区建议用"城市+区县"（如 "杭州西湖区"）。
        date: 可选，指定日期 "YYYY-MM-DD"（仅支持未来 4 天内）；
              不传则返回全部预报（约 4 天）。

    Returns:
        JSON 字符串，包含 city / province / reporttime / casts 数组
        casts 里每一项：{ date, week, dayweather, nightweather,
                        daytemp, nighttemp, daywind, ... }
    """
    if not AMAP_API_KEY:  # 没配 key
        return json.dumps({"error": "未配置 AMAP_API_KEY"}, ensure_ascii=False)  # 返回错误信息，不抛异常

    async with httpx.AsyncClient(timeout=10.0) as client:  # 开一个 HTTP 客户端，10 秒超时，用完自动关
        try:  # 网络可能出错
            # ---------- 第 1 步：城市名 → adcode ----------
            adcode = await _resolve_adcode(client, city)  # 等 _resolve_adcode 跑完，结果存到 adcode
            if not adcode:  # 查不到城市
                return json.dumps(  # 告诉调用方原因
                    {"error": f"无法解析城市: {city}，请用更规范的名称（如 '福州市'）"},  # 错误信息
                    ensure_ascii=False,  # 中文原样输出
                )  # 返回写完了

            # ---------- 第 2 步：拿 adcode 查天气 ----------
            response = await client.get(  # 等 client 里的 AMAP_WEATHER_URL 跑完
                AMAP_WEATHER_URL,  # 天气接口地址
                params={  # 查询参数
                    "key": AMAP_API_KEY,  # 高德的 key
                    "city": adcode,  # 查询的城市编码
                    "extensions": "all",   # "all" = 预报天气；"base" = 实况
                    "output": "JSON",  # 要 JSON 格式
                }  # 参数写完了
            )  # 请求写完了
            data = response.json()  # 解析返回的 JSON

            if data.get("status") != "1":  # 高德说失败了
                return json.dumps({  # 把它的错误信息带回去
                    "error": data.get("info", "查询失败"),  # 错误说明
                    "infocode": data.get("infocode"),  # 错误码
                }, ensure_ascii=False)  # 返回写完了

            forecasts = data.get("forecasts", [])  # 取预报列表
            if not forecasts:  # 是空的
                return json.dumps({"error": "未找到天气数据"}, ensure_ascii=False)  # 返回错误信息

            forecast = forecasts[0]  # 只有一座城，取第一条
            casts = forecast.get("casts", [])  # 取逐日预报

            # ---------- 第 3 步：如果指定日期，就筛出那一天 ----------
            if date:  # date 有值就走这里
                matched = [c for c in casts if c.get("date") == date]  # 只留那一天
                casts = matched if matched else casts  # 那天没有预报就给全部

            result = {  # 整理要返回的字段
                "city": forecast.get("city"),  # 城市名
                "adcode": forecast.get("adcode"),  # 城市编码
                "province": forecast.get("province"),  # 省份
                "reporttime": forecast.get("reporttime"),  # 预报发布时间
                "casts": casts,  # 逐日预报
            }  # 字典写完了
            return json.dumps(result, ensure_ascii=False, indent=2)  # 转成 JSON 文本返回

        except httpx.TimeoutException:  # 请求超时
            return json.dumps({"error": "请求超时"}, ensure_ascii=False)  # 返回错误信息
        except Exception as e:  # 其他错误
            return json.dumps({"error": str(e)}, ensure_ascii=False)  # 返回错误信息，不让子进程崩掉


if __name__ == "__main__":  # 直接运行才启动服务
    # stdio 传输：Server 从 stdin 读请求、往 stdout 写响应
    # 由 MCP Client 起一个子进程运行本文件
    mcp.run(transport="stdio")