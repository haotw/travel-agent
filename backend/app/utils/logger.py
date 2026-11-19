"""
全局日志器
用 loguru 统一日志格式与轮转策略
"""
import os  # os：拼日志目录的路径
import sys  # sys：控制台输出用 sys.stdout
from loguru import logger  # loguru 开箱就能用，不用自己写 Handler
from app.config import BASE_DIR  # 项目根目录，日志放在它下面

# 日志目录（不存在则创建）
LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)  # 目录不存在就建，已存在也不报错

# 清除 loguru 默认的 stderr handler，全部按我们自己的规则来
logger.remove()

# 1. 控制台输出（彩色、开发时观察用）
logger.add(
    sys.stdout,  # 第一路：输出到控制台
    level="INFO",  # INFO 及以上才显示
    format=(  # 控制台的格式
        "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "  # 绿色的时间
        "<level>{level: <8}</level> | "  # 带颜色的级别，宽度固定 8 位
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "  # 青色的模块、函数和行号
        "<level>{message}</level>"  # 消息内容
    ),  # 格式写完了
    colorize=True,  # 控制台要彩色
)  # 这一路配完了

# 2. 文件输出（应用日志，按天切分，保留 7 天）
logger.add(
    os.path.join(LOG_DIR, "app.log"),  # 第二路：写到 logs/app.log
    level="INFO",  # INFO 及以上都记
    rotation="00:00",      # 每天 0 点切一个新文件
    retention="7 days",    # 只保留最近 7 天
    encoding="utf-8",  # 文件编码，中文才不乱码
    # 文件里不要颜色标记
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
)  # 这一路配完了

# 3. 错误日志单独一份，方便排障
logger.add(
    os.path.join(LOG_DIR, "error.log"),  # 第三路：写到 logs/error.log
    level="ERROR",  # 只收错误
    rotation="00:00",  # 每天切一个新文件
    retention="30 days",  # 错误日志留 30 天
    encoding="utf-8",  # 文件编码
    # {exception} 会把完整堆栈写进去
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}\n{exception}",
)  # 这一路配完了

# 对外统一叫 app_logger，便于其他模块 from app.utils.logger import app_logger
app_logger = logger