"""把长回复压缩成一段摘要（用 DeepSeek）

压缩后的摘要存在 Message.content（会话列表预览用），全文存在 extra_info.original（前端显示详情用）
"""
from app.utils.llm_factory import get_deepseek_llm  # get_deepseek_llm：获取 DeepSeek 模型

_COMPRESS_PROMPT = (  # 常量 _COMPRESS_PROMPT，值是 「将以下行程规划内容压缩为 3…」
    "将以下行程规划内容压缩为 300 字以内的中文摘要，"  # 一项：「将以下行程规划内容压缩为 300…」
    "保留行程天数安排与核心亮点，直接输出摘要正文：\n\n"  # 文字接上一行（相邻字符串 Python 会自动拼起来）
)  # 括号收尾

# 超过这个长度才压缩，短的直接存原文
COMPRESS_THRESHOLD = 2000  # 闲聊、短回复根本到不了这里，省得白调一次模型


async def compress_content(full_text: str) -> str:  # 定义异步函数 compress_content：收 full_text，返回 str
    """压缩长文为摘要"""
    res = await get_deepseek_llm().ainvoke(_COMPRESS_PROMPT + full_text)  # 等 get_deepseek_llm 的结果 跑完，结果存到 res
    return res.content  # 把 res.content 交回给调用方