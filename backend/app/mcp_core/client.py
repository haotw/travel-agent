"""
MCP 客户端管理器
统一管理所有 MCP 服务连接
"""
import asyncio  # asyncio：异步、锁和跨线程调度
import os  # os：读 key、拼路径
import re  # re：日志里把 key 打码
import sys  # sys：判断是不是 Windows
import threading  # threading：Windows 下单独开一个线程跑事件循环
import time  # 统计每次 MCP 工具调用花了多久
from typing import Optional, List  # 类型提示
from dotenv import load_dotenv  # 把 .env 读进环境变量，配置里的 key 才取得到
from langchain_mcp_adapters.client import MultiServerMCPClient  # 连 MCP 服务拿工具的客户端
from app.utils.logger import app_logger  # 全项目共用的日志对象


load_dotenv()  # 模块一加载就读 .env

# 启动时没连上的服务，隔这么多秒补连一次（见 MCPClientManager.get_tools）
_RETRY_FAILED_SECONDS = 60


def _real_node_first(path_value: str) -> str:  # 把真 node.exe 的目录提到 PATH 最前面
    """Windows 上有些启动器（IDE、桌面端）会放一个 node.cmd 包装脚本在 PATH 前面，
    它会把 process.argv 改写掉。npx 再用这个 node 启动 MCP 时，MCP 会以为多了参数直接退出。
    这里找到第一个真正含 node.exe 的目录放最前面（排除 dsh 这类包装目录）。
    """
    if os.name != "nt":  # 非 Windows 不处理
        return path_value
    parts = [part for part in path_value.split(os.pathsep) if part]  # 拆 PATH
    real = [part for part in parts
            if "dsh" not in part.lower() and os.path.isfile(os.path.join(part, "node.exe"))]  # 真 node 目录
    if not real:  # 没找到真 node 就原样返回
        return path_value
    head = real[0]  # 第一个真 node 目录
    return os.pathsep.join([head] + [part for part in parts if part != head])  # 放最前面


# 认出错误信息里的 key、token，日志里打码用
_SECRET_IN_TEXT_RE = re.compile(r"(?i)((?:key|token|secret|authorization)[\"']?\s*[=:]\s*[\"']?(?:bearer\s+)?)[^\s&\"',}]+")


def _why(exc: BaseException) -> str:  # 把异常写成一句话，顺手把 key 打码
    """异常写成一句看得出原因的话，给日志用。TaskGroup 的报错只有"unhandled errors in a TaskGroup"，
    真正的原因包在里面，aigohotel-mcp 连不上好几轮都看不出是为什么。报错里可能带着地址，key、token 打码
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:  # 异常组一层层剥开
        exc = exc.exceptions[0]  # 只看第一个，最里面的才是真原因
    return _SECRET_IN_TEXT_RE.sub(r"\1***", f"{type(exc).__name__}: {exc}")  # 把密钥换成 ***，再拼上异常类型和内容


# Windows 下要用两个事件循环：
#   主循环必须是 Selector（psycopg 的异步连接池只认它，Proactor 会被拒绝），
#   可 Selector 在 Windows 上不能开子进程，而 stdio 方式的 MCP 服务就是子进程。
#   所以 MCP 的连接全放在一个单独的 Proactor 线程里跑，调工具时再跨线程调过去
_WIN = sys.platform == "win32"
_mcp_loop: Optional[asyncio.AbstractEventLoop] = None  # 专门跑 MCP 的事件循环，只有 Windows 用
_mcp_loop_lock = threading.Lock()  # 线程锁：防止两个请求同时建出两个循环


def _get_mcp_loop() -> asyncio.AbstractEventLoop:  # 取 MCP 专用的事件循环，没有就建
    """第一次用时创建 MCP 专用的 Proactor 事件循环（放在一个后台线程里一直跑）"""
    global _mcp_loop  # 要改模块级变量，声明一下
    if _WIN and (_mcp_loop is None or _mcp_loop.is_closed()):  # Windows 上还没有，或者已经关了
        with _mcp_loop_lock:  # 抢锁
            if _mcp_loop is None or _mcp_loop.is_closed():  # 抢锁期间别人可能已经建好了，再查一次
                _mcp_loop = asyncio.ProactorEventLoop()  # Proactor 循环才能开 stdio 子进程
                threading.Thread(  # 开一个线程专门跑它
                    target=_mcp_loop.run_forever, daemon=True, name="mcp-proactor-loop"  # 后台线程，主程序退出它也跟着退
                ).start()  # 线程跑起来
    return _mcp_loop  # 交回循环；非 Windows 这里是 None


async def _run_on_mcp_loop(coro):  # 把协程放到 MCP 循环上跑，再把结果拿回来
    """把 MCP 相关的协程放到 Proactor 线程上执行；不是 Windows 就直接执行"""
    if not _WIN:  # 不是 Windows
        return await coro  # 就地等，不用换循环
    return await asyncio.wrap_future(  # Windows：把跨线程的结果转成当前循环能等的对象
        asyncio.run_coroutine_threadsafe(coro, _get_mcp_loop())  # 把协程丢到 MCP 循环上
    )  # 调用写完了

class MCPClientManager:  # MCP 客户端管理器：全进程一份
    """
    MCP 客户端管理器（单例模式）
    """

    _instance: Optional['MCPClientManager'] = None  # 唯一的实例
    _configs: Optional[dict] = None          # 服务名 → 连接配置（不是 None 就说明初始化过了）
    _clients: Optional[dict] = None          # 服务名 → 这个服务自己的客户端（每个服务一个，互不影响）
    _tools: Optional[List] = None  # 所有工具的缓存
    _lock = asyncio.Lock()  # 单例的锁

    # 项目根目录（用于 stdio 服务）
    PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))

    # 环境变量（追加 PYTHONPATH）
    ENV_VARS = os.environ.copy()
    ENV_VARS["PYTHONPATH"] = PROJECT_ROOT + os.pathsep + ENV_VARS.get("PYTHONPATH", "")  # 子进程要 import app，所以把项目根放进 PYTHONPATH
    # 子进程里 npx 会再调 node；PATH 前面如果是包装脚本（IDE/桌面端的 node.cmd），
    # process.argv 会被改写，npx 启动的 MCP 会以为多了参数直接退出。
    # 真 node 目录提到最前面，npx 里再调 node 就是真的 node.exe
    ENV_VARS["PATH"] = _real_node_first(ENV_VARS.get("PATH", ""))

    # 服务器配置
    SERVER_CONFIGS = {
        # ========== 自建服务（stdio） ==========
        "weather": {  # 键 weather，内容在下面
            # 用"正在运行本服务的解释器"启动这个 MCP 服务：以前写死 python，
            # 从没激活虚拟环境的 shell 启动时，子进程会落到全局 Python 上，缺依赖直接退出
            "command": sys.executable,
            # -m：按模块的方式运行一个 Python 文件
            # app.mcp_core.servers.weather_server：天气服务的模块路径
            # 对应的文件是 app/mcp_core/servers/weather_server.py
            "args": ["-m", "app.mcp_core.servers.weather_server"],
            # 通信方式
            "transport": "stdio",
            # 环境变量
            "env": ENV_VARS,
        },  # 搜索服务配完了
        "search": {  # 自建的搜索服务
            "command": sys.executable,  # 同上：用当前解释器，不依赖 PATH 里的 python
            "args": ["-m", "app.mcp_core.servers.search_server"],  # -m 方式运行，包路径才找得到
            "transport": "stdio",  # 通过标准输入输出通信
            "env": ENV_VARS,  # 带上环境变量
        },  # 搜索服务配完了

        # ========== 外部服务（HTTP） ==========
        "amap": {  # 键 amap，内容在下面
            "url": f"https://mcp.amap.com/mcp?key={os.getenv('AMAP_API_KEY', '')}",  # 高德官方服务，key 放在地址里
            "transport": "http",  # 走 HTTP
        },  # 高德配完了
        # 以前用的 modelscope 托管地址已经不能用了（initialize 一律返回 400），改成用官方 npm 包、stdio 方式启动
        "12306-mcp": {
            # Windows 下 npx 其实是 npx.cmd，要通过 cmd /c 启动，不然子进程起不来；
            # macOS / Linux 没有 cmd，直接用 npx 启动
            "command": "cmd" if _WIN else "npx",
            "args": ["/c", "npx", "-y", "12306-mcp"] if _WIN else ["-y", "12306-mcp"],  # Windows 要 cmd /c npx；-y 表示不用确认直接跑
            "transport": "stdio",  # 通过标准输入输出通信
            "env": ENV_VARS,  # 带上 PATH（真 node 在前，避免 npx 调到包装脚本）
        },  # 12306 配完了
        "VariFlight-Aviation": {  # 飞常准航班服务
            # key 放在地址里
            "url": f"https://ai.variflight.com/servers/aviation/mcp/?api_key={os.getenv('VARIFLIGHT_API_KEY', '')}",
            "transport": "streamable_http",  # 走 streamable HTTP
        },  # 飞常准配完了
        "aigohotel-mcp": {  # 酒店服务
            "url": "https://mcp.aigohotel.com/mcp",  # 服务地址
            "transport": "streamable_http",  # 走 streamable HTTP
            "headers": {  # key 放在请求头里
                "Authorization": f"Bearer {os.getenv('AIGOHOTEL_MCP_API')}",  # Bearer 令牌
                "Content-Type": "application/json"  # 内容类型
           }  # 请求头写完了
        },  # 酒店服务配完了
        # 百炼联网搜索
        "bailian-websearch": {
            "url": "https://dashscope.aliyuncs.com/api/v1/mcps/WebSearch/mcp",  # 阿里云百炼的联网搜索
            "transport": "streamable_http",  # 走 streamable HTTP
            "headers": {  # key 放在请求头里
                "Authorization": f"Bearer {os.getenv('BAILIAN_API_KEY', '')}",  # 阿里云搜索使用独立 key
            },  # 请求头写完了
        }  # 联网搜索配完了
        }  # 七个服务配完了
    # 没有阿里云百炼 key 就不加载该搜索通道；Tavily 等其他搜索能力不受影响。
    if not os.getenv("BAILIAN_API_KEY", "").strip():
        SERVER_CONFIGS.pop("bailian-websearch", None)

    @classmethod  # 类方法：不用先建对象就能调
    async def get_instance(cls, servers: List[str] = None) -> 'MCPClientManager':  # 取单例，第一次调用时才初始化
        """获取单例实例"""
        if cls._instance is None:  # 第一次检查：已经有了就不用抢锁
            async with cls._lock:  # 抢锁，防止并发时建出两份
                if cls._instance is None:  # 第二次检查：抢锁期间可能别人已经建好了
                    instance = cls()                 # 初始化完了再赋值给 _instance，别人才能拿到（原因和 CheckpointerManager 一样）
                    await instance.initialize(servers=servers)  # 初始化好了才对外可见
                    cls._instance = instance  # 挂到单例上
        return cls._instance  # 把单例交回去

    @classmethod  # 类方法
    def reset_instance(cls):  # 清掉单例，下次重新初始化；测试时用
        """重置单例（用于测试）"""
        cls._instance = None  # 单例置空

    async def _load_tools(self) -> List:  # 给每个服务单独建客户端，一个挂了不影响别的
        """每个 MCP 服务单独加载：一个服务挂了只跳过它自己，不影响别的

        以前一个 MultiServerMCPClient 把 9 个连接放在同一个 TaskGroup 里，
        任何一个远程服务抖一下（偶尔 ConnectError），所有连接一起报废。
        现在每个服务一个客户端，用 gather 一起加载，失败的服务记日志、返回空列表
        """
        async def load_one(name: str, client: MultiServerMCPClient) -> List:  # 加载一个服务的工具，失败重试一次
            # 失败了自动再试一次：远程 MCP 握手会因为网络抖动偶尔失败
            # （aigohotel-mcp 碰到过连续两次启动失败，单独连又能连上），重试一次基本就好了
            for attempt in (1, 2):
                try:  # 可能失败
                    return await _run_on_mcp_loop(client.get_tools())  # 连上拿工具
                except Exception as e:  # 连不上
                    if attempt == 1:  # 第一次失败
                        # 记一条，key 已打码
                        app_logger.warning(f"⚠️ MCP 服务 {name} 加载失败，2 秒后重试: {_why(e)}")
                        await asyncio.sleep(2)  # 等 2 秒再试
                    else:  # 第二次也失败
                        # 记一条
                        app_logger.warning(f"⚠️ MCP 服务 {name} 重试仍失败（本轮跳过）: {_why(e)}")
                        return []  # 返回空列表，只跳过这一个服务

        clients = {n: MultiServerMCPClient({n: cfg}) for n, cfg in self._configs.items()}  # 每个服务一个客户端
        results = await asyncio.gather(*(load_one(n, c) for n, c in clients.items()))  # 并发加载，一个慢不会拖累别的太多
        self._clients = clients  # 存起来
        # 记下没连上的服务，get_tools 隔一阵只补连它们
        self._failed = {n for n, r in zip(clients, results) if not r}
        self._failed_at = time.monotonic()  # 记下这次补连的时间，60 秒后再试
        tools = [t for group in results for t in group]  # 把各服务的工具摊平成一个列表
        if not tools:  # 一个工具都没拿到
            raise RuntimeError("所有 MCP 服务均不可用")  # 抛错，由调用方决定怎么降级
        app_logger.info(f"✅ MCP 工具隔离加载完成: {len(tools)} 个（"  # 记一条
                        f"{sum(1 for r in results if r)}/{len(clients)} 服务在线）")  # 在线几个、总共几个
        return tools  # 交回全部工具

    async def initialize(self, servers: List[str] = None):  # 初始化：选要连的服务，预加载工具
        """
        初始化 MCP 客户端

        Args:
            servers: 要启用的服务列表，默认启用所有
        """
        if getattr(self, "_configs", None) is not None:  # 已经初始化过
            app_logger.warning("⚠️ MCP 客户端已初始化，跳过")  # 记一条
            return  # 不用再来一遍

        # 默认启用所有服务
        servers = servers or list(self.SERVER_CONFIGS.keys())
        configs = {k: v for k, v in self.SERVER_CONFIGS.items() if k in servers}  # 只留要连的服务

        app_logger.info(f"初始化 MCP: {list(configs.keys())}")  # 记一条
        self._configs = configs  # 配置存起来，有了它就算初始化过

        # 提前把工具加载好：在 Proactor 线程上建立连接（stdio 子进程要在那里开），每个服务单独加载
        try:
            self._tools = self._wrap_hopping(await self._load_tools())  # 加载工具并套上调用保护
        except Exception as e:  # 全部连不上也不能让服务起不来
            app_logger.warning(f"⚠️ 预加载工具失败: {e}")  # 记一条
            self._tools = []  # 工具先是空的，用到时再试

    @staticmethod  # 静态方法：不需要 self
    def _wrap_hopping(tools: List):  # 给每个工具套一层：记耗时、失败重试、报错不外露
        """给每个 MCP 工具包一层：调用时跳到 Proactor 线程上去执行（连接是在那个线程上建的）"""
        for t in tools:  # 每个工具
            original = getattr(t, "coroutine", None)  # 取它原来的调用函数
            if original is not None:  # 能取到才套
                async def _hopped(*args, _orig=original, _tool_name=t.name, **kwargs):  # 默认参数把当前循环的值固定下来，防止闭包都指向最后一个
                    # 调用失败时不抛异常：远程服务抖动、超时、配额用完时，把失败写成一段"工具结果"交给模型，
                    # 让模型跟用户说一声（比如"酒店信息暂时没查到"），
                    # 免得一个技术报错直接显示在聊天框里，流程也不会断
                    # 顺便记下每次调用的开始和结束时间，
                    # 几个工具的开始时间重叠，就说明它们确实是同时在跑的
                    _t0 = time.perf_counter()
                    app_logger.info(f"⏱️ MCP 工具 {_tool_name} 开始调用")  # 记一条
                    last_exc: Exception = RuntimeError("unknown")  # 记下最后一次的错误
                    # 运行中调用失败（比如几个请求同时打到 HTTP 服务把连接弄坏了），等一会儿再试一次
                    for attempt in (1, 2):
                        try:  # 可能失败
                            result = await _run_on_mcp_loop(_orig(*args, **kwargs))  # 放到 MCP 循环上调工具
                            suffix = "（第2次重试成功）" if attempt == 2 else ""  # 重试成功的提一句
                            app_logger.info(  # 记一条
                                # 耗时
                                f"⏱️ MCP 工具 {_tool_name} 调用完成，耗时 {time.perf_counter() - _t0:.2f}s{suffix}"
                            )  # 日志写完了
                            return result  # 把结果交回去
                        except Exception as e:  # 调用失败
                            last_exc = e  # 记下错误
                            app_logger.warning(  # 记一条
                                # 第几次、耗了多久
                                f"MCP 工具 {_tool_name} 第 {attempt} 次调用失败（{time.perf_counter() - _t0:.2f}s）: {_why(e)}"
                            )  # 日志写完了
                            # 服务端明确拒绝的（工具自己报 ToolException，或者 JSON-RPC 说请求、方法、参数不对），
                            # 说明连接本身是好的：同样的参数再试也一样，更不该把所有服务的连接都清掉。
                            # 超时这种 McpError 不算，照样重试、重置
                            _code = getattr(getattr(e, "error", None), "code", None)
                            if (any(c.__name__ == "ToolException" for c in type(e).__mro__)  # 工具自己报的错、参数错，重试也没用
                                    or _code in (-32600, -32601, -32602)):  # 这些错误码也一样
                                break  # 不再重试
                            if attempt == 1:  # 第一次失败
                                await asyncio.sleep(1.5)  # 等服务缓一下再试
                    else:  # for 循环没 break，说明两次都连不上
                        # 重试还是失败，说明连接已经坏了：把连接缓存清掉，
                        # 下一轮重新加载工具时会全部重新建立连接（不用重启后端）
                        MCPClientManager.invalidate()
                        app_logger.warning(  # 记一条
                            # 耗时
                            f"MCP 工具 {_tool_name} 重试仍失败（{time.perf_counter() - _t0:.2f}s），已重置连接缓存并降级返回"
                        )  # 日志写完了
                    # langchain-mcp-adapters 的工具声明了 response_format='content_and_artifact'，
                    # 所以失败时返回的也必须是 (content, artifact) 两项，不然 LangChain 会报
                    # "a two-tuple of the message content and raw tool output is expected"
                    return (
                        (  # 第一项是给模型看的内容
                            # 告诉模型这次没查到
                            f"【外部服务暂时不可用】{_tool_name} 本次调用失败（{type(last_exc).__name__}）。"
                            # 告诉模型怎么跟用户说
                            f"请向用户说明该信息暂无搜索到，建议稍后重试，或引导用户跳过此步骤继续行程规划；"
                            f"禁止向用户暴露技术报错细节。"  # 不许把技术细节告诉用户
                        ),  # 文字写完了
                        None,  # 第二项是 artifact，这里没有
                    )  # 返回值写完了
                t.coroutine = _hopped  # 把工具的调用函数换成套好的
        return tools  # 交回工具

    @classmethod  # 类方法
    def invalidate(cls):  # 连接坏了就清缓存，下次重连
        """连接坏了以后自己恢复：运行中调用把连接弄坏了（比如同时请求太多把 HTTP 服务打出 TaskGroup 异常，
        或者服务端断开了连接），就清掉客户端和工具缓存（_configs 留着，表示初始化过）；
        下次 get_tools() 会按配置全部重新连接，不用重启后端
        """
        cls._clients = None  # 清类属性
        cls._tools = None  # 清类属性
        if cls._instance is not None:  # 实例存在
            cls._instance._clients = None  # 也清实例属性
            cls._instance._tools = None  # 也清实例属性
        # 记一条
        app_logger.warning("♻️ MCP 连接缓存已重置（调用重试仍失败），下次获取工具时将重建全部服务连接")

    async def _reload_failed(self) -> None:  # 把之前没连上的服务再试一次
        """只补连没连上的那几个服务，连上了就把它们的工具加进缓存；已经在用的连接不动"""
        self._failed_at = time.monotonic()   # 先记时间：同时进来的请求看到刚试过，就不会重复补连
        for name in sorted(self._failed):  # 挨个试
            cfg = (self._configs or {}).get(name)  # 取这个服务的配置
            if cfg is None:  # 配置没了
                self._failed.discard(name)  # 不用再试
                continue  # 看下一个
            client = MultiServerMCPClient({name: cfg})  # 单独建一个客户端
            try:  # 可能还是连不上
                tools = await _run_on_mcp_loop(client.get_tools())  # 拿工具
            except Exception as e:  # 还是连不上
                # 记一条，下个周期再试
                app_logger.warning(f"⚠️ MCP 服务 {name} 补连仍失败（{_RETRY_FAILED_SECONDS} 秒后再试）: {_why(e)}")
                continue  # 看下一个
            if not tools or not self._tools:   # 没拿到工具；或者补连期间缓存被 invalidate 清了，下次会全部重连
                continue  # 看下一个
            self._tools = self._tools + self._wrap_hopping(tools)  # 把新工具加进缓存
            if self._clients is not None:  # 客户端缓存还在
                self._clients[name] = client  # 记下这个客户端
            self._failed.discard(name)  # 从失败名单里划掉
            app_logger.info(f"✅ MCP 服务 {name} 补连成功，新增 {len(tools)} 个工具")  # 记一条

    async def close(self):  # 应用关闭时调
        """关闭客户端"""
        if getattr(self, "_configs", None) is not None:  # 初始化过才要清
            self._configs = None  # 清配置
            self._clients = None  # 清客户端
            self._tools = None  # 清工具
            app_logger.info("MCP 客户端已关闭")  # 记一条

    # 对外用的入口（第一次用时才初始化）
    async def get_tools(self) -> List:
        """
        获取所有 MCP 工具

        Returns:
            LangChain 工具列表
        """
        if getattr(self, "_configs", None) is None:  # 没初始化就来拿，说明启动顺序错了
            raise RuntimeError("MCP 客户端未初始化，请先调用 initialize()")  # 直接报错

        # 如果已缓存，直接返回。启动时有服务没连上（比如 aigohotel-mcp 握手失败），以前缓存里就一直没有它的工具，
        # 只有重启后端或别的工具把连接弄坏（invalidate）才会再连；现在每隔 _RETRY_FAILED_SECONDS 秒只补连没连上的
        if self._tools:
            # 有没连上的服务
            if getattr(self, "_failed", None) and \
                    time.monotonic() - getattr(self, "_failed_at", 0.0) >= _RETRY_FAILED_SECONDS:
                await self._reload_failed()  # 补连一次
            return self._tools  # 交回工具

        # 没有缓存就重新获取：同样在 MCP 那个线程上建立连接，并包上跨线程调用（带重试）
        self._tools = self._wrap_hopping(await self._load_tools())
        return self._tools  # 交回工具


async def get_mcp_client(servers: List[str] = None) -> MCPClientManager:  # 给外面用的快捷函数
    """获取 MCP 客户端管理器实例"""
    return await MCPClientManager.get_instance(servers)  # 取单例
