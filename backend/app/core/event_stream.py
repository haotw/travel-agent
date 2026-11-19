"""一轮对话的事件管道

Agent 往里放事件，SSE 接口从里面读。放进去的顺序就是前端收到的顺序：skills → assistant* → itinerary_plans → done → 关闭。
一个事件流对应一条消息（SSE 里流关了，这次响应就结束了）
"""
import asyncio  # asyncio：Python 的异步框架，协程、锁、任务都在这
from app.core.events import AgentEvent  # AgentEvent：一条事件

_CLOSE = object()  # 表示"流结束了"的标记：一个独一无二的对象，只用 is 比较，不会和业务数据撞上


class EventStream:  # 定义类 EventStream
    """一个异步队列：生产的一方 push，消费的一方 async for"""

    def __init__(self) -> None:  # 构造方法：建对象时跑一次
        """一轮对话一条队列，不设上限"""
        self._queue: asyncio.Queue = asyncio.Queue()  # 内部就是个异步队列：后台任务往里放，接口从里取

    def push(self, event: AgentEvent) -> None:  # 定义方法 push：收 event，不返回值
        """放一条事件进去。用的是 put_nowait（同步的），在流式回调这种同步代码里也能直接调"""
        # 同步放进去：队列没有上限，put_nowait 不会卡住，在同步回调里也能直接调
        self._queue.put_nowait(event)

    def close(self) -> None:  # 定义方法 close：不用传参，不返回值
        """生产的一方说"放完了"，消费的一方读到这里就结束"""
        self._queue.put_nowait(_CLOSE)  # 放一个结束标记，告诉读的那边没有下一帧了

    def __aiter__(self) -> "EventStream":  # 定义方法 __aiter__：不用传参，返回 'EventStream'
        """自己就是迭代器，消费方直接 async for"""
        return self  # 返回自己，这样才能写 async for event in stream

    async def __anext__(self) -> AgentEvent:  # 定义异步方法 __anext__：不用传参，返回 AgentEvent
        """取下一条；取到结束标记就停下"""
        item = await self._queue.get()  # 队列空就在这等，不占线程；有东西就醒
        # 用 is 比是不是同一个对象，不用 == 比值：业务数据再像也不会被当成"结束了"
        if item is _CLOSE:
            raise StopAsyncIteration  # 抛这个异常，async for 就正常结束
        return item  # 普通帧交给读的那边