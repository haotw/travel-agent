"""两种缓存（四种卡片共用）

- PayloadCache：发卡片时存一份候选，用户提交时拿出来核对"选的在不在候选里"；
- SignatureCache：同一批段第二次查时直接用上次的结果，不再重复调外部接口。

两个都用 Generic[T] 写，T 是各卡片的 Payload 类型（TrainMultiSegmentPayload、HotelMultiSegmentPayload……），
一份代码装四种数据，类型检查器还能帮忙查错
"""
import time  # time.monotonic：算缓存的存活时间
from typing import Callable, Generic, Optional, TypeVar  # Generic、TypeVar：一份代码装四种卡片的数据

from app.utils.logger import app_logger  # 全项目共用的日志对象

# T：某一种卡片的 Payload 类型
T = TypeVar("T")


class PayloadCache(Generic[T]):  # 提交核对用的缓存：记下推给用户的那份卡片
    """提交核对用的候选缓存：按 cache_key（会话 id）分开存，几个会话同时用不会互相覆盖

    超过 capacity 就踢掉最早写进来的那条（和 SignatureCache 一样）；
    每个会话只存一条（store 会覆盖），上限比平时同时在用的会话数多得多
    """

    _DEFAULT_KEY = "_"  # 没传会话 id 时用的键

    def __init__(self, name: str, capacity: int = 128):  # 构造方法，收缓存名和容量
        """name 只用来打日志；capacity 是最多存几个会话"""
        self.name = name  # 缓存名，打日志时用
        self.capacity = capacity  # 最多存多少条
        self._data: dict[str, T] = {}  # 真正存数据的字典

    def get(self, cache_key: Optional[str] = None) -> Optional[T]:  # 取缓存，没有返回 None
        """取这个会话最近一次发出去的候选，没有就返回 None"""
        return self._data.get(cache_key or self._DEFAULT_KEY)  # 没传键就用默认键

    def discard(self, cache_key: Optional[str] = None) -> None:
        self._data.pop(cache_key or self._DEFAULT_KEY, None)

    def store(self, payload: T, cache_key: Optional[str] = None) -> None:  # 存一份
        """存这个会话的候选（用户提交时拿来核对）"""
        key = cache_key or self._DEFAULT_KEY  # 没传键就用默认键
        # 先删再写：给字典里已有的键重新赋值不会改变它的位置，不删的话，一个一直在用的会话
        # 会因为"第一次写得早"被当成最旧的先踢掉
        self._data.pop(key, None)
        self._data[key] = payload  # 写到最后，字典按写入顺序排
        if len(self._data) > self.capacity:       # 简单控制一下容量：超了就踢掉最早写进来的那条
            self._data.pop(next(iter(self._data)))  # 超容量就踢掉最早写进来的那条


class SignatureCache(Generic[T]):  # 段签名缓存：同样的路线不重复查
    """查询结果缓存：同一个会话、同一批段，第二次直接用上次的结果，不再重复调外部接口

    is_complete 回答"这份结果值不值得缓存"，由调用方决定：
    - 航班 / 自驾 / 住宿：有一段有结果就缓存。没有机场码这种段本来就查不出来，重试也没用；
    - 高铁：传 ttl_seconds，查到的结果（包括"没有班次"）都缓存一小段时间。
      以前"某段没车"不缓存，结果最慢的路线每次都要重查；现在 90 秒内直接复用，
      卡片上会标查询时间，过期了自然重查。
    超过 capacity 就踢掉最早写进来的那条
    """

    def __init__(self, name: str, capacity: int = 32, ttl_seconds: float | None = None):  # 构造方法
        """name 只用来打日志；capacity 是最多存几批；ttl_seconds 为空表示不过期"""
        self.name = name  # 缓存名，打日志时用
        self.capacity = capacity  # 最多存多少条
        self.ttl_seconds = ttl_seconds  # 存活时间（秒）
        self._data: dict[str, tuple[T, float]] = {}  # key → (payload, 写入时的 monotonic)

    def _make_key(self, conversation_id: str, sig: str) -> str:  # 键由会话 id 和路线签名拼成，不同会话互不影响
        """会话 id 和段签名拼成一个 key：同一批段，不同会话也分开存"""
        return f"{conversation_id}#{sig}"  # 拼起来

    def get(  # 取缓存
            self,  # 方法本身
            conversation_id: str,  # 哪个会话
            sig: str,  # 哪条路线
            is_complete: Callable[[T], bool] = lambda _p: True,  # 判断结果够不够完整，默认都算完整
    ) -> Optional[T]:  # 没有时返回 None
        """取缓存：有、没过期、而且 is_complete 说值得用，才用"""
        key = self._make_key(conversation_id, sig)  # 拼键
        entry = self._data.get(key)  # 按键取
        if entry is None:  # 没有
            return None  # 返回 None
        cached, stored_at = entry  # 拆出内容和写入时间
        if self.ttl_seconds is not None and time.monotonic() - stored_at > self.ttl_seconds:  # 过期了
            self._data.pop(key, None)  # 顺手删掉
            app_logger.info(f"⌛ [{self.name}] 缓存已过期（{self.ttl_seconds:g}s），重新查询")  # 记一条
            return None  # 当没有
        # 读：不值得复用的当成没命中，留给下一次重新查
        if not is_complete(cached):
            app_logger.debug(f"[{self.name}] 缓存命中但不完整，不复用")  # 记一条
            return None  # 不完整就当没有，下次重新查
        app_logger.info(f"🎯 [{self.name}] 命中段签名缓存")  # 记一条
        return cached  # 交回缓存的结果

    def store(  # 存一份
            self,  # 方法本身
            conversation_id: str,  # 哪个会话
            sig: str,  # 哪条路线
            payload: T,  # 要存的内容
            is_complete: Callable[[T], bool] = lambda _p: True,  # 判断结果够不够完整
    ) -> None:  # 不返回值
        """存缓存：is_complete 说值得存才存，并记下写入时间"""
        # 写：值不值得缓存由调用方传的 is_complete 决定
        if not is_complete(payload):
            # 记一条
            app_logger.warning(f"⚠️ [{self.name}] payload 不值得缓存，不写签名缓存（留给下次重试）")
            return  # 查得不完整的不存，用户重试时才能重新查
        key = self._make_key(conversation_id, sig)  # 拼键
        self._data.pop(key, None)    # 重新写也挪到最后
        self._data[key] = (payload, time.monotonic())  # 写到最后，记下写入时间
        if len(self._data) > self.capacity:      # 简单控制一下容量：超了就踢掉最早写进来的那条
            self._data.pop(next(iter(self._data)))  # 超容量就踢掉最早的那条
