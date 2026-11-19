"""
旅行规划 Agent：一个 Agent 加上步骤中间件，跑完整个规划流程
"""
from langchain.agents import create_agent  # LangChain 1.x 的装配函数
from app.core.state import TravelState  # Agent 的状态结构
from app.core.checkpointer import get_checkpointer  # 短期记忆
from app.core.store import get_store  # 长期记忆
from app.utils.llm_factory import get_qwen_llm  # 模型客户端
from app.core.middleware import StepConfigMiddleware  # 按步骤收放工具的中间件
from app.agents.handoffs.step_config import get_step_config  # 七步配置
from app.utils.logger import app_logger  # 全项目共用的日志对象


def get_llm():  # 执行器和这里共用一个取模型的入口
    """主对话用的千问模型（参数只在 llm_factory 里维护一份）"""
    return get_qwen_llm()  # 千问，默认流式


def _all_step_tools(step_config: dict) -> list:  # 把七步的工具合成总表：图里要注册全部工具
    """把各步骤用到的工具合在一起（按名字去重）

    create_agent 要一张"所有可能被调用的工具"的总表，模型发起调用时按名字在这张表里找工具来执行。
    直接从各步骤的工具表合出来，就不用再手抄一份、改了一边忘了另一边。
    没给任何步骤的工具（比如 12306 查车票）也就不在表里，模型凭空写出调用也执行不了
    """
    tools: dict = {}  # 按工具名去重，同一个工具可能出现在好几步
    for cfg in step_config.values():  # 每一步的配置
        for t in cfg["tools"]:  # 这一步的每个工具
            tools.setdefault(t.name, t)  # 同名只留第一个
    return list(tools.values())  # 交回去重后的工具列表


async def create_travel_agent():  # 装配 Agent：模型 + 工具 + 状态 + 中间件 + 两种记忆
    """建一个旅行规划 Agent（每轮对话都会建一次，状态存在 checkpointer 里，所以不会丢）"""

    app_logger.info("创建 Travel Agent...")  # 记一条

    step_config = await get_step_config()  # 拿七步配置；MCP 连不上也能拿到
    agent = create_agent(  # 真正的装配
        model=get_llm(),  # 模型
        tools=_all_step_tools(step_config),  # 注册全部工具，每一步能用哪些由中间件决定
        state_schema=TravelState,  # 用我们自己的状态结构
        middleware=[StepConfigMiddleware(step_config)],  # 挂上按步骤收放工具的中间件
        checkpointer=await get_checkpointer(),  # 短期记忆：这个会话走到哪一步、选了什么，存在 PostgreSQL
        store=await get_store(),  # 长期记忆：用户的偏好、去过的地方
    )  # 参数写完了

    app_logger.info("✅ Travel Agent 创建完成")  # 记一条

    return agent  # 交回装配好的 Agent
