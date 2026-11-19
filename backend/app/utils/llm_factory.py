"""模型工厂：项目里要用聊天模型的地方都从这里拿
- get_qwen_llm(): 主对话模型（千问）
- get_deepseek_llm(): 辅助模型（压缩长回复；行程清单已经不用它提炼了）
"""
from langchain_openai import ChatOpenAI  # 走 OpenAI 兼容协议的客户端，千问和 DeepSeek 都能用
from app.config import settings  # 模型名、地址、key 都从配置里拿，这里不写死


def get_qwen_llm(
    streaming: bool = True,
    *,
    temperature: float | None = None,
    model_name: str | None = None,
) -> ChatOpenAI:  # 千问客户端：统一走配置中的 OpenAI 兼容地址
    """
    获取千问模型（兼容 OpenAI 接口协议）

    参数：
    - streaming: 是否启用流式输出。对话 Agent 建议开；离线 JSON 提炼建议关。

    返回：
    - 已配置好 base_url / api_key / temperature 的 ChatOpenAI 实例
    """
    return ChatOpenAI(  # 同样走 OpenAI 兼容协议，换地址和 key 就行
        model=model_name or settings.qwen_model_name,
        base_url=settings.qwen_base_url,
        api_key=settings.qwen_api_key,
        temperature=settings.qwen_temperature if temperature is None else temperature,
        max_tokens=settings.qwen_max_tokens,      # 8000
        streaming=streaming,  # 要不要边生成边返回；调用方可以按需关掉
    )  # 千问的参数配完了


def get_deepseek_llm() -> ChatOpenAI:  # DeepSeek 客户端：只干压缩摘要这种辅助活，便宜
    """
    获取 DeepSeek 模型（压缩长回复、离线提炼 JSON 用）
    温度设 0.3，追求稳定输出而非创造性。
    """
    return ChatOpenAI(  # 同样走 OpenAI 兼容协议，换地址和 key 就行
        model=settings.deepseek_model_name,  # DeepSeek 的模型名
        base_url=settings.deepseek_base_url,  # DeepSeek 的接口地址
        api_key=settings.deepseek_api_key,  # DeepSeek 的 key
        temperature=0.3,  # 温度调低一点，摘要要稳，不用发挥
        streaming=False,  # 摘要整段拿就行，不用流式
    )  # DeepSeek 的参数配完了
