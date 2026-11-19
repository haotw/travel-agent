"""
SQLAlchemy 基础配置
"""
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker  # 异步会话、异步引擎、会话工厂
from sqlalchemy.orm import DeclarativeBase, declared_attr  # ORM 基类，以及按类动态生成属性的工具
from app.config import settings  # 连接串从配置里拿

# 这段字符串只是说明，不执行。下面是多行字符串，# 写进去也会变成内容，所以注释只能放在这
"""
作用：这是所有具体数据库模型（如 User, Order 等）的父类
自动生成表名：通过 __tablename__，当你定义一个名为 UserInfo 的类时，它在数据库里的表名会自动变成 userinfo。
转换为字典：提供了一个 to_dict() 实例方法，方便后续将数据库查询出来的对象直接转换成 JSON 字典返回给前端。
"""  # 多行字符串到这结束


class Base(DeclarativeBase):  # 所有表模型的基类
    """基础模型类"""

    @declared_attr  # 按类动态生成表名
    def __tablename__(cls) -> str:  # 表名：没单独写 __tablename__ 就用它
        """自动生成表名（类名转小写）"""
        return cls.__name__.lower()  # 默认表名就是类名转小写

    def to_dict(self):  # 把一行数据转成字典
        """转换为字典"""
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}  # 遍历这张表的所有列，取出对应的值


# 创建异步引擎
engine = create_async_engine(
    settings.database_url.replace("postgresql://", "postgresql+asyncpg://"),  # 换成 asyncpg 异步驱动
    echo=settings.debug,  # SQL 日志：echo=True 时会在控制台打印所有执行的 SQL 语句，方便在 Debug 模式下排错
    pool_size=10,  # pool_size=10 表示常驻 10 个数据库连接
    max_overflow=20  # 表示在高峰期最多可以额外创建 20 个连接，防止连接数耗尽导致程序崩溃。
)  # 引擎配完了

# 创建异步会话工厂
async_session_maker = async_sessionmaker(
    engine,  # 绑定上面的引擎
    class_=AsyncSession,  # 会话用异步的
    expire_on_commit=False  # 提交后对象属性不过期，异步里再查库会报错
    # 在同步 SQLAlchemy 中，提交事务后对象会失效（再次访问属性会触发重新查询）；
    # 但在异步环境中，重新查询非常麻烦且容易报错，设为 False 可以保证提交后依然能读取对象里的数据。
)


# 作用：相当于一个“生产数据库会话的流水线”。

# 作用：这是一个非常标准且安全的数据库会话生命周期管理器，
# 主要用于 FastAPI 的依赖注入（Depends(get_db)）。
async def get_db() -> AsyncSession:
    """获取数据库会话（依赖注入）"""
    async with async_session_maker() as session:  # 开一个新会话，用完自动关
        try:  # 接口出错要回滚
            yield session  # 接口跑完才回到这里：成功就 commit，出异常就 rollback
            await session.commit()  # 接口跑完没出错，提交
        except Exception:  # 接口跑出错了
            await session.rollback()  # 回滚，这次改动作废
            raise  # 继续往外抛，让全局异常处理接住
        finally:  # 不管成没成功
            await session.close()  # 把连接还给连接池


async def init_db():  # 建表：只有初始化脚本会调
    """初始化数据库表"""
    async with engine.begin() as conn:  # 开一个事务
        await conn.run_sync(Base.metadata.create_all)  # create_all 是同步方法，用 run_sync 包一下
    # 作用：通常在项目启动时调用。它会检查所有继承自 Base 的模型，如果数据库里没有对应的表，就自动创建出来。