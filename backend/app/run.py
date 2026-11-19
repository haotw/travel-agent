"""
启动脚本 - Windows 兼容版本（强制 SelectorEventLoop）
"""
import sys  # sys：判断操作系统
import asyncio  # asyncio：手动建事件循环
import selectors  # selectors：Windows 下选 Select 模式
import os  # os：设置环境变量
# 限制OpenBLAS单线程运行，解决内存抢占问题
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"  # 同上，另一个数学库的线程数
# 必须在导入任何其他模块之前设置！
if sys.platform == "win32":
    # 创建 selector
    selector = selectors.SelectSelector()
    # 创建基于 selector 的事件循环
    loop = asyncio.SelectorEventLoop(selector)
    # 设置为当前事件循环
    asyncio.set_event_loop(loop)
    # 设置策略（防止后续代码创建新的 ProactorEventLoop）
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn  # 要等事件循环换好再导入 uvicorn

if __name__ == "__main__":  # 直接运行这个文件才启动服务
    # 关键：使用 uvicorn.Server 手动运行，而不是 uvicorn.run()
    config = uvicorn.Config(
        "app.main:app",  # 要跑的应用，写成字符串
        host="0.0.0.0",  # 监听所有网卡
        port=8000,  # 端口
        reload=False,  # 不开热重载，否则事件循环又会被换掉
        loop="none",  # 关键！告诉 uvicorn 不要创建新的事件循环
    )  # 配置写完了
    server = uvicorn.Server(config)  # 自己建 Server，才能用上面的事件循环

    # 使用我们创建的 SelectorEventLoop 运行
    loop = asyncio.get_event_loop()
    loop.run_until_complete(server.serve())  # 在这个循环里跑到服务结束