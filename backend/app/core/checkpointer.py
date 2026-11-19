import asyncio  # asyncio.Lock：防止并发时建出两份连接池
from typing import Optional  # Optional：初始化之前这些属性还是 None
from contextlib import asynccontextmanager  # 把生成器函数变成 async with 能用的上下文
from psycopg_pool import AsyncConnectionPool  # 异步连接池，复用数据库连接
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # 把会话状态存进 PostgreSQL 的 checkpointer
from app.config import settings  # 连接串从配置里拿
from app.utils.logger import app_logger  # 全项目共用的日志对象


# ============== CheckpointerManager 单例 ==============

class CheckpointerManager:  # 管 checkpointer 的单例：全进程只建一个连接池
    """Checkpointer 管理器（单例模式）

    职责：
    - 管理 PostgreSQL 异步连接池
    - 管理 AsyncPostgresSaver 实例
    - 保证全局只有一份
    """

    _instance: Optional['CheckpointerManager'] = None  # 类属性存唯一的实例，一开始没有
    _lock = asyncio.Lock()  # 类级别的锁，双重检查要用

    def __init__(self):  # 构造方法，这里不连库，真正连库放在 initialize
        """连接池和 checkpointer 都等 initialize() 再建"""
        self.pool: Optional[AsyncConnectionPool] = None  # 连接池，初始化后才有值
        self.checkpointer: Optional[AsyncPostgresSaver] = None  # checkpointer，初始化后才有值

    @classmethod  # 类方法：不用先建对象就能调
    async def get_instance(cls) -> 'CheckpointerManager':  # 取单例，第一次调用时才初始化
        """获取单例实例（线程/协程安全）

        使用"双重检查锁定"模式：
        - 快速路径：无锁读，绝大多数请求命中已初始化的实例，零开销
        - 慢速路径：只有第一次未初始化时才拿锁串行创建
        """
        # ━━━ 第一重检查（无锁，快速路径）━━━━━━━━━━━━━━━━
        if cls._instance is None:
            # ━━━ 获取锁（只有一个协程能进入）━━━━━━━━━━━
            async with cls._lock:
                # ━━━ 第二重检查（有锁，安全路径）━━━━━━━━━
                if cls._instance is None:
                    # 先在局部变量里初始化好，成功了再赋给 _instance。顺序反过来的话，初始化还在 await 时，
                    # 并发进来的请求在第一重检查就看到"已经有实例"，拿走一个还没初始化完的；初始化一旦失败，
                    # 这个半成品还会一直挂在 _instance 上，之后每次都报"未初始化"
                    instance = cls()
                    await instance.initialize()  # 先初始化好，连不上就在这抛异常
                    cls._instance = instance  # 全部成功才挂到单例上，别人拿不到半成品
        return cls._instance  # 把单例交回去

    async def initialize(self):  # 建连接池、建表，异步操作不能放 __init__ 里
        """初始化连接池和 Checkpointer"""

        # 防御性检查：重复初始化直接跳过
        if self.checkpointer is not None:
            app_logger.warning("⚠️ Checkpointer 已初始化，跳过")  # 已经初始化过，打个提醒
            return  # 不用再来一遍

        try:  # 连库可能失败，失败要记日志再抛
            app_logger.info("初始化 PostgreSQL Checkpointer...")  # 记一条，启动慢的时候知道卡在哪

            # 创建异步连接池
            self.pool = AsyncConnectionPool(
                conninfo=settings.database_url,  # PostgreSQL 连接字符串
                min_size=2,  # 最小空闲连接数
                max_size=20,  # 最大连接数
                # 这个值怎么定：
                # 公式：max_size ≈ PostgreSQL 的 max_connections / 应用实例数
                # 例如：PG max_connections=100, 部署 4 个 Pod → max_size=25
                # 留一些余量给管理连接（如监控、迁移）
                timeout=30,

            )  # 连接池参数写完了

            # 打开连接池（真正建立底层连接）
            await self.pool.open()

            # 创建 Checkpointer
            self.checkpointer = AsyncPostgresSaver(self.pool)
            await self.checkpointer.setup()  # 自动建 checkpoints 那几张表，已有就跳过

            app_logger.info("✅ Checkpointer 初始化完成")  # 到这才算好

        except Exception as e:  # 初始化失败走这里
            app_logger.error(f"❌ Checkpointer 初始化失败: {e}")  # 把原因记进日志
            raise  # 继续往外抛，启动时就能看到错

    async def close(self):  # 应用关闭时调，把连接都还掉
        """关闭连接池"""
        if self.pool:  # 连接池建过才关
            await self.pool.close()  # 关掉连接池
            app_logger.info("Checkpointer 连接池已关闭")  # 记一条

    def get_checkpointer(self) -> AsyncPostgresSaver:  # 拿 checkpointer 对象，调用方用它存取状态
        """获取 Checkpointer 实例"""
        if self.checkpointer is None:  # 还没初始化就来拿，说明启动顺序错了
            raise RuntimeError("Checkpointer 未初始化，请先调用 initialize()")  # 直接报错，比后面拿到 None 再崩好查
        return self.checkpointer  # 交回去

# ============== 便捷函数 ==============
async def get_checkpointer() -> AsyncPostgresSaver:  # 给外面用的快捷函数：拿到单例里的 checkpointer
    """
    获取全局 Checkpointer 实例

    用法：
        checkpointer = await get_checkpointer()
        graph = builder.compile(checkpointer=checkpointer)
    """
    manager = await CheckpointerManager.get_instance()  # 启动时把单例建好
    return manager.get_checkpointer()  # 交回 checkpointer


# ============== FastAPI lifespan 集成 ==============

@asynccontextmanager  # 让它能写在 async with 里
async def checkpointer_lifespan():  # 给 main.py 的 lifespan 用：进来初始化，出去自动关
    """
    Checkpointer 生命周期管理器（供 FastAPI lifespan 嵌套使用）

    用法（见 app/main.py）：
        async with checkpointer_lifespan():
            yield
    """
    manager = await CheckpointerManager.get_instance()  # 启动时把单例建好
    try:  # 后面不管发生什么都要关连接池
        yield manager.get_checkpointer()  # 把 checkpointer 交出去，应用就在这段时间里跑
    finally:  # 应用要关了
        await manager.close()  # 关掉连接池