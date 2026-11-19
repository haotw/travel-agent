"""前后端共用的事件格式

Agent 这边只管产出事件（一个 dict），不关心是用 SSE 还是别的方式发出去；
发给前端时再由接口层把事件写成 SSE 的一帧：data: {"role", "content", "code"?}

role 的取值是和前端约定好的，两边都不能自己改名。
"""
from typing import Any, TypedDict  # TypedDict：给字典标上每个键的类型，运行时还是普通字典


class AgentEvent(TypedDict):  # 一帧事件长什么样：前后端都按这个结构来
    """一条事件"""
    role: str  # 这帧是什么类型，前端按它决定怎么渲染
    content: Any  # 这帧的内容，文字或字典都行
    code: int | None  # 只有 done / end 这两种帧带状态码，其余都是 None


# 事件类型（就是前端读的 role 字段）
ROLE_ASSISTANT = "assistant"        # 一小段回复文字
ROLE_SKILLS = "skills"              # 技能执行中的状态提示 {"skill_name","title","desc"}
# 聊天里的交互卡片 {"skill_name","data"}：前端按 skill_name 找到对应组件，把卡片画在聊天流里。
# 和上面的 skills 不一样，这一帧带着完整数据，用户要在卡片上点选
ROLE_SKILL_UI = "skill_ui"
ROLE_ITINERARY = "itinerary_plans"  # 行程清单的生成进度 {"status","id","message"}
ROLE_DONE = "done"                  # 这一轮结束了
ROLE_ERROR = "error"                # 业务出错
ROLE_END = "end"                    # 整个连接要断开（比如登录过期，code=401）


def make_event(role: str, content: Any = None, code: int | None = None) -> AgentEvent:  # 造一帧事件的工厂函数，全项目都用它，字段不会写漏
    """拼一条事件"""
    return {"role": role, "content": content, "code": code}  # 拼成字典返回；三个键永远都在，前端不用判断有没有