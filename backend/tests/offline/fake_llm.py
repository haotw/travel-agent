"""离线测试用的假模型：按脚本依次吐出 AIMessage，支持流式（正文按 4 字一块切）和工具调用

script 里放 AIMessage，或者 callable(messages, kwargs) -> AIMessage；calls 记下每次调用时模型看到的工具和 tool_choice，
可以用来检查中间件有没有把该摘的工具摘掉
"""
from typing import Any, AsyncIterator, Callable
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult


class ScriptedLLM(BaseChatModel):
    script: list = []          # 元素是 AIMessage，或 callable(messages, kwargs) -> AIMessage
    calls: list = []           # 记录每次调用的 (system 提示长度, 工具名列表, tool_choice)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, tool_choice=None, **kw):
        names = [getattr(t, "name", None) or (t.get("function", {}) or {}).get("name") or t.get("name") for t in tools]
        return self.bind(_tool_names=names, _tool_choice=tool_choice)

    def _next(self, messages, kwargs) -> AIMessage:
        self.calls.append({"tools": kwargs.get("_tool_names"), "tool_choice": kwargs.get("_tool_choice"),
                           "n_msgs": len(messages)})
        item = self.script.pop(0) if self.script else AIMessage(content="（脚本已用完）")
        return item(messages, kwargs) if callable(item) else item

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self._next(messages, kwargs))])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs) -> AsyncIterator[ChatGenerationChunk]:
        msg = self._next(messages, kwargs)
        text = msg.content or ""
        for i in range(0, len(text), 4):
            ch = ChatGenerationChunk(message=AIMessageChunk(content=text[i:i + 4]))
            yield ch
        if msg.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
                {"name": tc["name"], "args": __import__("json").dumps(tc["args"], ensure_ascii=False),
                 "id": tc["id"], "index": i} for i, tc in enumerate(msg.tool_calls)]))
        if not text and not msg.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content=""))
