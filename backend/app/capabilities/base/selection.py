"""交通候选怎么挑：卡片上给哪几趟、自动代选选哪一趟（高铁、航班、快速通道共用）

以前两件事都是"按发车时间排好，取最前面几趟"：
- 卡片永远只给最早的 10 趟。12306 一天几十趟车，凌晨 00:07 的 K214 在里面，下午、晚上的车用户根本看不到；
- 自动代选在这 10 趟里挑"历时 + 票价"最低的，于是挑出了 00:07 出发的普快、05:18 出发的返程车。
现在：
1. 06:00 前、22:00 以后出发的算不合理时间，排到后面，合理时间的车不够用时才用；
2. 卡片：按综合分取最好的 N 趟（不再只看最早的），再按发车时间排好给用户看；
3. 自动代选：每段按它在行程里的位置有一个合适的出发时段——去程上午走（下午就能玩）、
   返程下午到晚上走（白天还能玩）、中间换城上午到中午走——离这个时段越远扣分越多。
   和最好的那趟分数差不多的（最多 3 趟）里用随机数挑一趟：不同会话不会总落在同一趟，
   但同一个会话、同一段每次挑的都一样（随机种子由会话 id + 段号算出来），用户报问题时能复现

全是纯函数，用例见 tests/test_transport_selection.py
"""
import hashlib  # hashlib：算会话种子
import random  # random：在差不多好的几趟里随机挑
from typing import Any, Callable, Iterable, Optional  # 类型提示

# 出发时刻在这个范围外算不合理（凌晨、深夜），单位：一天里的第几分钟
_EARLIEST, _LATEST = 6 * 60, 22 * 60

# 每段合适的出发时段
_WINDOWS = {"out": (7 * 60, 11 * 60), "mid": (8 * 60, 14 * 60), "back": (14 * 60, 20 * 60)}

# 时段外每差 1 分钟扣 1 分。分数口径和 train_score 一样：1 分大约等于多坐 1 分钟车，
# 也就是"早走半小时"和"多坐半小时车"算一样亏
_WINDOW_WEIGHT = 1.0

# 和最好那趟差在 30 分以内的算"差不多"，在里面随机挑，最多 3 趟
_NEAR_BEST, _NEAR_MAX = 30.0, 3


def clock_minutes(hhmm: Any) -> Optional[int]:  # 把"09:30"换算成分钟
    """"07:39" → 459；解析不出来返回 None"""
    try:  # 格式可能不对
        h, m = str(hhmm or "").strip()[:5].split(":")  # 只取前 5 个字符，按冒号切开
        return int(h) * 60 + int(m)  # 小时乘 60 再加分钟
    except ValueError:  # 格式不对
        return None  # 返回 None


def leg_role(index: int, total: int) -> str:  # 这一段算去程、中间段还是返程
    """第 index 段（从 0 数）在行程里的位置：out 去程 / mid 中间换城 / back 返程"""
    if index == 0:  # 第一段
        return "out"  # 去程
    return "back" if index == total - 1 else "mid"  # 最后一段是返程，其余是中间段


def reasonable_time(hhmm: Any) -> bool:  # 发车时间是不是在合理范围，太早太晚都不好
    """06:00~22:00 之间出发算合理"""
    t = clock_minutes(hhmm)  # 换算成分钟
    return t is not None and _EARLIEST <= t < _LATEST  # 在最早和最晚之间才算


def window_penalty(hhmm: Any, role: str) -> float:  # 发车时间偏离理想时段就加罚分
    """离这一段合适的出发时段有多远（扣分）；时刻解析不出来不扣"""
    t = clock_minutes(hhmm)  # 换算成分钟
    if t is None:  # 算不出
        return 0.0  # 不罚
    lo, hi = _WINDOWS.get(role, _WINDOWS["mid"])  # 取这种段的理想时段
    return _WINDOW_WEIGHT * (lo - t if t < lo else t - hi if t > hi else 0)  # 早了或晚了都按差多少分钟乘权重


def seed_of(*parts: Any) -> int:  # 用会话信息算种子：同一个会话每次挑的都一样
    """把会话 id、段号这些拼起来算一个随机种子：同样的输入永远得到同样的种子"""
    return int(hashlib.md5("|".join(map(str, parts)).encode("utf-8")).hexdigest()[:8], 16)  # 拼起来算 MD5，取前 8 位转成整数


# 挑要显示的候选：先按合理时间和分数排，再按发车时间展示
def shortlist(items: Iterable, dep_of: Callable[[Any], str], score_of: Callable[[Any], float], limit: int) -> list:
    """卡片上给哪几趟：合理时间的优先、综合分低的优先，取 limit 趟，再按发车时间排好"""
    ranked = sorted(items, key=lambda x: (not reasonable_time(dep_of(x)), score_of(x)))  # 时间合理的排前面，分数小的排前面
    return sorted(ranked[:limit], key=lambda x: dep_of(x) or "")  # 取前几个，按发车时间排好给用户看


def pick(items: Iterable, dep_of: Callable[[Any], str], score_of: Callable[[Any], float],  # 代码代选一个候选
         role: str, seed: int) -> Optional[Any]:  # 段的类型和种子
    """自动代选挑一趟：综合分 + 时段扣分，在分数差不多的几趟里按种子随机挑；没有候选返回 None"""
    items = list(items)  # 先转成列表
    if not items:  # 一个都没有
        return None  # 返回 None
    pool = [x for x in items if reasonable_time(dep_of(x))] or items  # 优先在时间合理的里挑，都不合理才用全部
    # 算总分：原分数加时段罚分
    scored = sorted(((score_of(x) + window_penalty(dep_of(x), role), i, x) for i, x in enumerate(pool)),
                    key=lambda t: (t[0], t[1]))  # 按总分排序，序号防止分数相同时比对象
    best = scored[0][0]  # 最好的分数
    near = [x for s, _, x in scored if s - best <= _NEAR_BEST][:_NEAR_MAX]  # 和最好的差不多的留几个
    return random.Random(seed).choice(near)  # 用种子随机挑，结果可复现
