"""评测公共配置

作用：
1. 把项目根目录加入 sys.path，evaluation/ 下的测试能直接 `from app.xxx import ...`；
2. 关掉 DeepEval 的遥测上报。
评测要的 DASHSCOPE_API_KEY 等不在这里读：被测模块一 import 就会加载 app.config.settings，它自己读项目根的 .env。

评测目录独立于业务代码（app/），跑法：`uv run pytest evaluation/ -v`
或 deepeval 集成跑法：`deepeval test run evaluation/test_router.py`。
"""
import asyncio  # asyncio：Windows 下换事件循环
import os  # os：设置环境变量
import sys  # sys：改 sys.path
from pathlib import Path  # Path：算项目根

# Windows 下异步客户端要 Selector 事件循环，和 app/run.py 一致
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# Windows 控制台默认 GBK：日志和 print 里的中文/emoji 会报 UnicodeEncodeError，
# 把真正的测试输出淹掉、还可能让进程退出码变成 1。统一改成 utf-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # 不是 TextIOWrapper 时跳过
        pass

# 关闭 DeepEval 遥测上报（posthog 外网不可达时刷错误噪音）
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")

# 评测/CI 强制关闭 LangSmith 上报：
# 1. 中文内容上报时 langsmith 内部按 latin-1 编码会失败，往 stderr 刷错误、并让进程退出码变成 1，
#    自动化脚本会把「测试全过」误判成「评测失败」；
# 2. 评测是离线可重复的，不需要往外部平台传调用链。
# 环境变量优先于 .env，所以这里直接覆盖，不受 .env 里 LANGSMITH_TRACING=true 影响。
os.environ["LANGSMITH_TRACING"] = "false"

# 项目根目录 = evaluation/ 的上一级
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 确保项目根在 sys.path 首位（优先导入本项目 app 包，避免同名包冲突）
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))  # 把项目根插进去，evaluation 才 import 得到 app


def pytest_sessionfinish(session, exitstatus):  # pytest 跑完所有用例后调一次
    """把端到端评测结果写到 e2e_metrics.json，供 compare_branches.py 对比分支"""
    try:  # 没跑 e2e 时 import 失败也无所谓，不能影响退出码
        from evaluation.test_e2e import write_metrics
        write_metrics()  # 有结果才写，没结果直接返回
    except Exception:  # 评测结果写盘失败不影响测试结论
        pass