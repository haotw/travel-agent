"""
配置管理模块
用 pydantic-settings 读 .env 并做类型校验
"""
import os  # os：拼路径、读环境变量都靠它
from functools import lru_cache  # lru_cache 缓存函数结果，同样的调用只算一次
from pydantic import AliasChoices, Field  # Field 给字段配默认值；AliasChoices 兼容旧环境变量名
from pydantic_settings import BaseSettings, SettingsConfigDict  # BaseSettings 自动读 .env 的配置基类

# 项目根目录（这个文件所在的 app/ 的上一级）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Settings(BaseSettings):  # 定义配置类 Settings，字段从 .env 自动读进来
    """应用全局配置"""

    # ============== 应用基础 ==============
    app_env: str = Field(default="development", alias="APP_ENV")  # 对应 .env 的 APP_ENV，没配就用 「development」
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")  # 对应 .env 的 APP_HOST，没配就用 「0.0.0.0」
    app_port: int = Field(default=8000, alias="APP_PORT")  # 对应 .env 的 APP_PORT，没配就用 8000
    debug: bool = Field(default=False, alias="DEBUG")  # 对应 .env 的 DEBUG，没配就用 False

    # ============== JWT ==============
    jwt_secret_key: str = Field(  # 对应 .env 的 JWT_SECRET_KEY
        default="travel-jwt-secret-change-in-prod",  # 默认值：「travel-jwt-sec…」
        alias="JWT_SECRET_KEY"  # 对应外部的名字：「JWT_SECRET_KEY」
    )  # Field 的参数写完了

    # ============== 主对话 LLM（OpenAI 兼容接口） ==============
    # 学校模型使用 QWEN_API_KEY；暂时兼容旧的 DASHSCOPE_API_KEY，方便旧 .env 平滑迁移。
    # 阿里云百炼联网搜索改用独立的 BAILIAN_API_KEY，二者不再混用。
    qwen_api_key: str = Field(
        validation_alias=AliasChoices("QWEN_API_KEY", "DASHSCOPE_API_KEY")
    )
    qwen_model_name: str = Field(default="qwen3.8-chat", alias="QWEN_MODEL_NAME")  # 学校接口当前开放的通用千问模型
    qwen_base_url: str = Field(  # 对应 .env 的 QWEN_BASE_URL
        default="https://api.llm.ustc.edu.cn/v1",  # 学校 OpenAI 兼容接口
        alias="QWEN_BASE_URL"  # 对应外部的名字：「QWEN_BASE_URL」
    )  # Field 的参数写完了
    qwen_temperature: float = 0.7  # 字段 qwen_temperature：默认 0.7
    qwen_max_tokens: int = 8000  # 字段 qwen_max_tokens：默认 8000
    # 主对话单次调用超时（秒）。流式调用里它是"多久没收到新内容就断"；非流式（路由、结构化提取、压缩）是整次调用上限。
    # 行程生成是最慢的一步，120 秒是上限不是预期耗时
    llm_timeout_s: float = Field(default=120.0, alias="LLM_TIMEOUT_S")
    # 失败重试几次。SDK 默认 2，会把最坏耗时乘成 120×3=360 秒，所以这里压到 1
    llm_max_retries: int = Field(default=1, alias="LLM_MAX_RETRIES")

    # ============== 意图路由的韧性（超时 / 并发闸门 / 熔断） ==============
    # 路由只输出一行 PLAN/CHAT，正常 1–3 秒；超过这个时间就别等了，按词表降级
    router_timeout_s: float = Field(default=3.0, alias="ROUTER_TIMEOUT_S")
    # 同时最多几个路由请求在飞。满了不排队，直接走规则（排队只会让延迟不可控）
    router_gate: int = Field(default=8, alias="ROUTER_GATE")
    # 连续失败几次打开熔断；打开后多少秒内直接降级，到期只放一个请求试探
    router_fails_to_open: int = Field(default=3, alias="ROUTER_FAILS_TO_OPEN")
    router_open_seconds: float = Field(default=30.0, alias="ROUTER_OPEN_SECONDS")

    # ============== LangSmith ==============
    langsmith_api_key: str = Field(default="", alias="LANGSMITH_API_KEY")  # 对应 .env 的 LANGSMITH_API_KEY，没配就用 空字符串
    langsmith_project: str = Field(default="travel-planner-dev", alias="LANGSMITH_PROJECT")  # 对应 .env 的 LANGSMITH_PROJECT
    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")  # 对应 .env 的 LANGSMITH_TRACING，没配就用 False
    langsmith_endpoint: str = Field(  # 对应 .env 的 LANGSMITH_ENDPOINT
        default="https://api.smith.langchain.com",  # 默认值：「https://api.sm…」
        alias="LANGSMITH_ENDPOINT"  # 对应外部的名字：「LANGSMITH_ENDP…」
    )  # Field 的参数写完了

    # ============== 数据库 ==============
    postgres_host: str = Field(default="localhost", alias="POSTGRES_HOST")  # 对应 .env 的 POSTGRES_HOST，没配就用 「localhost」
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")  # 对应 .env 的 POSTGRES_PORT，没配就用 5432
    postgres_db: str = Field(alias="POSTGRES_DB")  # 对应 .env 的 POSTGRES_DB，必填，没有默认值
    postgres_user: str = Field(alias="POSTGRES_USER")  # 对应 .env 的 POSTGRES_USER，必填，没有默认值
    postgres_password: str = Field(alias="POSTGRES_PASSWORD")  # 对应 .env 的 POSTGRES_PASSWORD，必填，没有默认值

    # ============== 外部服务 ==============
    amap_api_key: str = Field(default="", alias="AMAP_API_KEY")  # 对应 .env 的 AMAP_API_KEY，没配就用 空字符串
    # 高德每个接口每秒最多发几个请求。个人开发者额度不高，具体多少在高德控制台的流量限制里看；
    # 超了高德会返回 10021 CUQPS_HAS_EXCEEDED_THE_LIMIT。行程清单补坐标、补路线按这个数排队发
    amap_qps: float = Field(default=3.0, alias="AMAP_QPS")
    # 浏览器访问后端用的地址，比如 https://travel.example.com（末尾不带 /）。
    # 行程清单的地图封面图指向后端的 /api/v1/maps/static，由后端带着 key 去取，key 不出后端。
    # 不填就写相对路径：前后端同域、或者前端开发服务器把 /api 代理到后端时能用
    public_base_url: str = Field(default="", alias="PUBLIC_BASE_URL")
    # 规划类回复（行程、预算、卡片说明）是整段算好再发的，这两个决定发多快：每秒约多少字、再长的正文最多发几秒。
    # 前端自己做了打字效果的话，RENDER_CHARS_PER_SECOND 填 0（一次发完）
    render_chars_per_second: float = Field(default=80.0, alias="RENDER_CHARS_PER_SECOND")
    render_max_seconds: float = Field(default=20.0, alias="RENDER_MAX_SECONDS")  # 对应 .env 的 RENDER_MAX_SECONDS，没配就用 20.0
    tavily_api_key: str = Field(default="", alias="TAVILY_API_KEY")  # 对应 .env 的 TAVILY_API_KEY，没配就用 空字符串
    qq_map_key: str = Field(default="", alias="QQ_MAP_KEY")  # 对应 .env 的 QQ_MAP_KEY，没配就用 空字符串

    deepseek_api_key: str = Field(default="", alias="DEEP_SEEK_API_KEY")  # 对应 .env 的 DEEP_SEEK_API_KEY，没配就用 空字符串
    deepseek_base_url: str = Field(  # 对应 .env 的 DEEPSEEK_BASE_URL
        default="https://api.deepseek.com",  # 默认值：「https://api.de…」
        alias="DEEPSEEK_BASE_URL"  # 对应外部的名字：「DEEPSEEK_BASE_…」
    )  # Field 的参数写完了
    deepseek_model_name: str = Field(  # 对应 .env 的 DEEPSEEK_MODEL_NAME
        default="deepseek-v4-flash",  # 默认值：「deepseek-v4-fl…」
        alias="DEEPSEEK_MODEL_NAME"  # 对应外部的名字：「DEEPSEEK_MODEL…」
    )

    # ============== 评测/质检裁判（独立配额） ==============
    # 在线质检（quality_check_service）和离线评测（evaluation/）都用这一组。
    # 单独配是为了：① 裁判和主对话（千问）不同模型族，减少"自己评自己"的相关偏差；
    # ② 走 DeepSeek 的配额，不跟学校端点的规划请求抢并发（以前质检一跑 90 秒，下一轮对话就慢）。
    # 三个都不填时：地址用 DeepSeek 的、key 复用 DEEP_SEEK_API_KEY、模型用下面的默认值
    eval_model_name: str = Field(default="deepseek-flash", alias="EVAL_MODEL_NAME")  # 裁判用哪个模型
    eval_base_url: str = Field(default="https://api.deepseek.com", alias="EVAL_BASE_URL")  # 裁判的接口地址
    eval_api_key: str = Field(default="", alias="EVAL_API_KEY")  # 裁判的 key；留空复用 DeepSeek 的

    # pydantic-settings 的元配置
    model_config = SettingsConfigDict(
        env_file=os.path.join(BASE_DIR, ".env"),  # 从哪个文件读配置：拼路径
        env_file_encoding="utf-8",  # 配置文件的编码：「utf-8」
        case_sensitive=False,  # 环境变量名区分大小写吗：False
        extra="ignore"  # 忽略 .env 里没定义的多余字段
    )  # SettingsConfigDict 的参数写完了

    @property  # 当属性用：不用加括号就能读
    def database_url(self) -> str:  # 定义方法 database_url：不用传参，返回 str
        """生成 PostgreSQL 连接字符串"""
        return (  # 返回 拼好的文字「postgres…」
            f"postgresql://{self.postgres_user}:{self.postgres_password}"  # 一项：拼好的文字「postgres…」
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"  # 文字接上一行（相邻字符串 Python 会自动拼起来）
        )  # 括号收尾

    @property
    def eval_key(self) -> str:  # 裁判用的 key
        """裁判的 key：没单独配就复用 DeepSeek 的（DEEP_SEEK_API_KEY）"""
        return self.eval_api_key or self.deepseek_api_key  # 单独配了用自己的，否则复用

    @property
    def eval_base(self) -> str:  # 裁判用的接口地址
        """裁判的接口地址：EVAL_BASE_URL 填了用自己的，没填用 DeepSeek 的"""
        return self.eval_base_url or self.deepseek_base_url  # 空字符串才回退

@lru_cache  # 缓存结果，整个进程只算一次
def get_settings() -> Settings:  # 定义函数 get_settings：不用传参，返回 Settings
    """获取配置单例（用 lru_cache 保证进程内只创建一次）"""
    return Settings()  # 建 Settings 对象返回


# 全局配置对象，其他模块直接 from app.config import settings 使用
settings = get_settings()
