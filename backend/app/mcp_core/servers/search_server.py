"""
搜索服务 MCP Server
使用 Tavily API 搜索旅游相关信息
"""
import os  # os：读 key
import json  # json：工具返回 JSON 文本
from dotenv import load_dotenv  # 把 .env 读进环境变量
import httpx  # httpx：调 Tavily 接口
from fastmcp import FastMCP  # 几行代码写一个 MCP 服务

load_dotenv()  # 子进程也要读 .env

mcp = FastMCP("search-service")  # 建 MCP 服务，起个名字

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")  # Tavily 的 key
TAVILY_URL = "https://api.tavily.com/search"  # Tavily 搜索接口地址


@mcp.tool()  # 注册成 MCP 工具
async def search_travel_info(query: str, max_results: int = 5) -> str:  # 搜旅行信息
    """
    搜索旅游相关信息（景点、攻略、美食、住宿等）。

    Args:
        query: 搜索关键词，如 "西安必去景点"、"成都美食推荐"、
               "北京交通指南"、"杭州住宿攻略" 等
        max_results: 返回结果数量，默认 5 条，最多 10 条

    Returns:
        JSON 字符串，包含：
        - answer: Tavily 生成的问题摘要（相当于"直接的回答"）
        - results: 详细结果列表（title / url / content）
    """
    if not TAVILY_API_KEY:  # 没配 key
        return json.dumps({"error": "未配置 TAVILY_API_KEY"}, ensure_ascii=False)  # 返回错误信息

    max_results = min(max_results, 10)  # 最多 10 条，防止模型要太多

    async with httpx.AsyncClient(timeout=30.0) as client:  # 开一个 HTTP 客户端，30 秒超时
        try:  # 网络可能出错
            response = await client.post(  # 发搜索请求
                TAVILY_URL,  # 接口地址
                json={  # 请求体
                    "api_key": TAVILY_API_KEY,  # Tavily 的 key
                    "query": query,  # 搜索词
                    "search_depth": "basic",       # basic / advanced 两种深度
                    "max_results": max_results,  # 最多几条
                    "include_answer": True,        # 让 Tavily 直接给摘要
                },  # 请求体写完了
            )  # 请求写完了

            if response.status_code != 200:  # 状态码不对
                return json.dumps(  # 返回错误信息
                    {"error": f"API 请求失败: {response.status_code}"},  # 带上状态码
                    ensure_ascii=False,  # 中文原样输出
                )  # 返回写完了

            data = response.json()  # 解析返回的 JSON
            result = {  # 只留要用的字段，别把整包都塞给模型
                "query": query,  # 搜索词
                "answer": data.get("answer"),  # Tavily 给的摘要
                "results": [  # 搜索结果列表
                    {  # 每条结果
                        "title": r.get("title"),  # 标题
                        "url": r.get("url"),  # 地址
                        "content": r.get("content", "")[:300],  # 截断，防泄漏
                    }  # 这一条写完了
                    for r in data.get("results", [])  # 遍历 Tavily 的结果
                ],  # 列表写完了
            }  # 字典写完了
            return json.dumps(result, ensure_ascii=False, indent=2)  # 转成 JSON 文本返回

        except httpx.TimeoutException:  # 请求超时
            return json.dumps({"error": "请求超时"}, ensure_ascii=False)  # 返回错误信息
        except Exception as e:  # 其他错误
            return json.dumps({"error": str(e)}, ensure_ascii=False)  # 返回错误信息


if __name__ == "__main__":  # 直接运行才启动服务
    mcp.run(transport="stdio")  # 通过标准输入输出通信