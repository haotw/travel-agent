"""把已存的行程清单里带 key 的高德静态图地址换成后端代理地址

为什么要跑：以前清单里的地图封面图地址带着高德 key。key 轮换以后，这些旧地址会全部失效（图片裂掉），
而且旧 key 也一直暴露在数据库和浏览器里。

用法（项目根目录）：
    python -m app.scripts.migrate_static_map_urls            # 只统计，不改（默认）
    python -m app.scripts.migrate_static_map_urls --apply    # 真的改
先不带 --apply 跑一遍看要改多少处；改之前建议先备份 itinerary_plans 表。重复执行是安全的（换过的不会再换）
"""
import asyncio  # asyncio：跑异步主函数
import copy  # copy：先复制再改，方便比较
import sys  # sys：读命令行参数

from sqlalchemy import select  # select 拼查询语句

from app.models.base import async_session_maker  # 自己开数据库会话
from app.models.itinerary_plan import ItineraryPlan  # 清单表
from app.services.static_map import rewrite_plan_images  # 把旧地址换成代理地址


async def main(apply: bool) -> None:  # 迁移主函数：默认只统计，--apply 才真改
    """逐份清单检查；apply 为 False 只统计，为 True 才写回数据库"""
    rows_changed = urls_changed = 0  # 改了几份清单、几个地址
    async with async_session_maker() as db:  # 开一个数据库会话
        for row in (await db.execute(select(ItineraryPlan))).scalars():  # 一份份看
            new_data, n = rewrite_plan_images(copy.deepcopy(row.plan_data or {}))  # 复制一份再改
            if not n:  # 没有要改的
                continue  # 看下一份
            rows_changed += 1  # 清单数加 1
            urls_changed += n  # 地址数累加
            if apply:  # 真要改
                row.plan_data = new_data      # 整个换掉，SQLAlchemy 才知道 JSON 字段变了
        if apply:  # 真要改
            await db.commit()  # 提交
    mode = "已修改" if apply else "需要修改（未改，加 --apply 执行）"  # 输出的说法
    print(f"{mode}：{rows_changed} 份清单，{urls_changed} 个图片地址")  # 运维脚本，用 print 看结果就够了


if __name__ == "__main__":  # 直接运行才执行
    asyncio.run(main("--apply" in sys.argv[1:]))  # 命令行带了 --apply 才真改