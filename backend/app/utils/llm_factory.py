"""模型工厂：项目里要用聊天模型的地方都从这里拿
- get_qwen_llm(): 主对话模型（千问）
- get_deepseek_llm(): 辅助模型（压缩长回复；行程清单已经不用它提炼了）
- get_eval_llm(): 评测/质检裁判（默认 DeepSeek，走独立配额）
"""
from langchain_openai import ChatOpenAI  # 走 OpenAI 兼容协议的客户端，千问和 DeepSeek 都能用
from app.config import settings  # 模型名、地址、key 都从配置里拿，这里不写死


def get_qwen_llm(
    streaming: bool = True,
    *,
    temperature: float | None = None,
    model_name: str | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
) -> ChatOpenAI:  # 千问客户端：统一走配置中的 OpenAI 兼容地址
    """
    获取千问模型（兼容 OpenAI 接口协议）

    参数：
    - streaming: 是否启用流式输出。对话 Agent 建议开；离线 JSON 提炼建议关。
    - max_tokens: 覆盖默认上限。路由这种只输出几十个 token 的调用要传小值；
      默认 8000 在部分网关上会按最大长度预留，延迟明显变高。
    - timeout: 单次调用超时（秒）。默认 LLM_TIMEOUT_S=120：
      流式下是"多久没收到新内容就断"，非流式是整次调用上限。
    - max_retries: 失败重试次数。默认 LLM_MAX_RETRIES=1，避免"超时 × 重试"把等待乘起来。

    返回：
    - 已配置好 base_url / api_key / temperature 的 ChatOpenAI 实例
    """
    return ChatOpenAI(  # 同样走 OpenAI 兼容协议，换地址和 key 就行
        model=model_name or settings.qwen_model_name,
        base_url=settings.qwen_base_url,
        api_key=settings.qwen_api_key,
        temperature=settings.qwen_temperature if temperature is None else temperature,
        max_tokens=settings.qwen_max_tokens if max_tokens is None else max_tokens,  # 没传就用默认 8000
        timeout=settings.llm_timeout_s if timeout is None else timeout,  # 单次调用超时，默认 120 秒
        max_retries=settings.llm_max_retries if max_retries is None else max_retries,  # 默认 1 次重试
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


def get_eval_llm(
    *,
    temperature: float = 0.0,
    model_name: str | None = None,
) -> ChatOpenAI:  # 评测/质检的裁判，默认走 DeepSeek 独立配额
    """获取评测裁判模型（在线质检 + evaluation/ 离线评测共用）

    为什么单独一个入口，不复用 get_qwen_llm：
    1. 裁判和主对话同属千问族时，等于"自己评自己"，偏差会被系统性低估；
    2. 质检一跑 90 秒、三项分数串行打分，跟学校的规划请求抢同一个端点的并发，
       用户这一轮规划慢，下一轮追问也被拖慢。走 DeepSeek 的配额就不抢了。

    参数：
    - temperature: 裁判温度，默认 0（同一份行程每次打分一样）
    - model_name: 临时换裁判模型；不传就用 EVAL_MODEL_NAME（默认 deepseek-flash）

    返回：
    - 配好 base_url / api_key 的 ChatOpenAI 实例；没配 key 时直接报错，
      不要等到后台任务里才 401（那会被 run_quality_check 的 try 吞掉，看起来像"质检没跑"）
    """
    api_key = settings.eval_key  # 裁判的 key：EVAL_API_KEY，没配就复用 DEEP_SEEK_API_KEY
    if not api_key:  # 一个都没有
        raise RuntimeError(
            "质检/评测裁判缺少 API key：请在 .env 里配置 DEEP_SEEK_API_KEY"
            "（或单独配 EVAL_API_KEY），然后重启服务"
        )  # 启动期/评测期就报清楚，别等到调用时才 401
    return ChatOpenAI(  # 和千问一样走 OpenAI 兼容协议
        model=model_name or settings.eval_model_name,  # 裁判模型名
        base_url=settings.eval_base,  # 裁判的接口地址
        api_key=api_key,  # 裁判的 key
        temperature=temperature,  # 默认 0，打分要稳定
        max_tokens=2048,  # 裁判只输出分数和理由，不需要长文
        streaming=False,  # 裁判整段拿就行
    )  # 裁判的参数配完了
