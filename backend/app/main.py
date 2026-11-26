"""
FastAPI 应用入口
"""
import os  # os：拼静态目录的路径
from contextlib import asynccontextmanager  # 把生成器函数变成 lifespan 要的上下文
from fastapi import FastAPI  # FastAPI 应用类
from fastapi.responses import Response  # Response：/metrics 要返回纯文本
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest  # 指标接口的响应类型和导出函数
from fastapi.exceptions import RequestValidationError  # 参数校验失败时抛的异常
from fastapi.middleware.cors import CORSMiddleware  # 跨域中间件
from fastapi.staticfiles import StaticFiles  # 托管静态文件
from app.config import settings  # 全局配置，下面查 JWT 密钥
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.api.v1 import conversations, cities, itinerary_plans, maps, messages, users, skills, metrics as metrics_api  # 所有接口模块
import app.core.metrics  # noqa: F401  先把指标注册上，/metrics 一启动就列得出全部指标名
from app.core.response import (  # 统一响应模块里的三样东西
    global_http_middleware,  # 兜底异常的中间件
    validation_exception_handler,  # 参数校验失败的处理函数
    wrap_json_middleware,  # 统一包成 {code,msg,data}
)  # 导入写完了


@asynccontextmanager  # 让它能当 lifespan 用：yield 前是启动，yield 后是关闭
async def lifespan(app: FastAPI):  # FastAPI 启动时自动调它
    """应用生命周期管理"""
    import asyncio  # 放函数里 import，只有这里用

    # 打印一下当前用的事件循环（调试用）
    loop = asyncio.get_running_loop()
    app_logger.info(f"FastAPI 使用的事件循环: {type(loop).__name__}")  # Windows 下这里应该是 SelectorEventLoop

    from app.core.checkpointer import checkpointer_lifespan  # 放函数里 import：导入 main 时不连带拉起数据库
    from app.mcp_core.client import MCPClientManager  # 同上，MCP 模块也放这里
    from app.core.store import store_lifespan  # 同上，长期记忆模块也放这里

    app_logger.info("🚀 启动途灵 RouteMind 服务...")  # 记一条，启动日志从这开始
    # 登录令牌和地图封面图的签名都靠这个密钥，太短能被暴力试出来，就能伪造任意用户的登录。
    # 现在只报错不拦启动，免得本地开发直接起不来；上生产前应改成不达标就拒绝启动
    if len(settings.jwt_secret_key) < 32 or settings.jwt_secret_key == "travel-jwt-secret-change-in-prod":
        app_logger.error(  # 只报错不拦启动，本地开发不至于起不来
            # 告诉你怎么生成新密钥
            "🔐 JWT_SECRET_KEY 太短或是默认值（至少 32 位随机字符）。生成一个新的填进 .env："
            "python -c \"import secrets; print(secrets.token_urlsafe(48))\""  # 提示语接上一行
        )  # 日志写完了

    async with checkpointer_lifespan():  # 先起短期记忆，退出这块时自动关
        app_logger.info("✅ Checkpointer 已就绪")  # 到这短期记忆就好了

        # 2. 启动长期记忆 Store
        async with store_lifespan():
            app_logger.info("✅ Store 已就绪")  # 到这长期记忆就好了

            # 3. 初始化 MCP
            mcp = await MCPClientManager.get_instance()
            app_logger.info("✅ MCP 服务初始化成功")  # 到这 MCP 就好了；哪个服务连不上也不影响启动

            yield  # 应用就在这里运行，收到关闭信号才往下走

            # --- 关闭：上面的 async with 会按相反顺序自动退出，这里只需要手动关掉 MCP ---

            await mcp.close()  # 关闭 MCP 客户端
            app_logger.info("MCP 服务已关闭")  # 记一条

        # store_lifespan 在这里自动退出

    # checkpointer_lifespan 在这里自动退出

    app_logger.info("应用已关闭")  # 到这全部关完了


app = FastAPI(  # 建 FastAPI 应用，下面都往它身上挂东西
    title="途灵 RouteMind 旅行规划系统",  # 接口文档的标题
    description="途灵 RouteMind 多 Agent 智能旅行规划服务",  # 接口文档的说明
    version="1.0.0",  # 接口文档的版本号
    lifespan=lifespan  # 启动和关闭时跑上面的 lifespan
)  # 应用建好了

app.add_middleware(  # 最先注册的中间件在最里层
    CORSMiddleware,  # 加跨域头，让别的端口的页面能调接口
    allow_origins=["*"],  # 允许所有来源；上线前要改成具体域名
    allow_credentials=True,  # 允许带凭据
    allow_methods=["*"],  # 允许所有方法
    allow_headers=["*"],  # 允许所有请求头
)  # 跨域配完了

# 全局异常处理 + 参数校验（返回 {code,msg,data}）
app.middleware("http")(global_http_middleware)
# 响应包装中间件最后注册，就在最外层，异常处理返回的内容不会再被包一次
app.middleware("http")(wrap_json_middleware)
app.add_exception_handler(RequestValidationError, validation_exception_handler)  # 参数校验失败时交给它，回 422 和中文提示

# 所有接口都挂在 /api/v1 下面
app.include_router(users.router, prefix="/api/v1")
app.include_router(cities.router, prefix="/api/v1")  # 全国城市（出发地选一个、目的地可以选多个）
app.include_router(conversations.router, prefix="/api/v1")  # 会话管理接口
app.include_router(messages.router, prefix="/api/v1")  # 发消息（SSE）+ 拉历史消息
app.include_router(itinerary_plans.router, prefix="/api/v1")  # 行程清单
app.include_router(skills.router, prefix="/api/v1")  # 聊天里那几张卡片的提交接口
app.include_router(maps.router, prefix="/api/v1")  # 行程清单地图封面图（后端代理，key 不出后端）
app.include_router(metrics_api.router, prefix="/api/v1")  # 通道指标（看板/排查用）


@app.get("/metrics", include_in_schema=False)  # Prometheus 来这里拉指标，不进接口文档
async def metrics():  # 指标接口
    """Prometheus 拉取指标（不带登录校验，上线时在 Nginx 只放内网访问）"""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)  # 导出全部指标，按 Prometheus 要的格式返回


image_folder = os.path.join(os.getcwd(), "image")  # 静态目录放在启动目录下的 image
os.makedirs(image_folder, exist_ok=True)  # 目录不存在就建
app.mount("/image", StaticFiles(directory=image_folder))  # 把它挂到 /image 路径下


@app.get("/")  # 根路径：健康检查用
async def root():  # 健康检查接口
    """健康检查：服务活着就回 healthy，顺手告诉你接口文档在 /docs"""
    return {  # 返回服务状态
        "status": "healthy",  # 状态
        "service": "RouteMind Travel Planner",  # 服务名
        "version": "1.0.0",  # 版本号
        "docs": "/docs"  # 文档地址
    }  # 字典写完了
