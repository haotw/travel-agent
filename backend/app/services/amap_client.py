"""后端直接调高德 Web 服务的统一入口：限频率、被限流就重发、记指标

行程清单补坐标（place/text）、补路线（direction/driving）、地图封面（staticmap）都走这里。
天气和自驾路线走的是 MCP，不经过这里。

高德按"账号 × 接口"限每秒请求数（QPS），超了返回 infocode 10021 CUQPS_HAS_EXCEEDED_THE_LIMIT，
超出的请求直接被拒、不排队。所以一个接口一个闸门，两次请求的发起时间至少隔 1/AMAP_QPS 秒。

已知限制：闸门在进程内存里。服务现在是单进程跑的（app/run.py），够用；
以后开多进程或多实例，要把闸门挪到 Redis，不然各进程各算各的，加起来还是会超
"""
import asyncio  # asyncio：闸门的锁和等待

import httpx  # httpx：发请求

from app.config import settings  # key 和 QPS 从配置里拿
from app.core.metrics import AMAP_REQUESTS  # 高德请求的计数器
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 这几个都是"请求太频繁"：10021 账号×接口、10020 key×接口、10019 接口总量、10014/10015 服务端、10004 每分钟
_QPS_CODES = {"10004", "10014", "10015", "10019", "10020", "10021"}


class RateGate:  # 频率闸门：限两次发起的间隔，不是限同时几个
    """一个接口一个闸门：前后两次请求的发起时间至少隔 1/qps 秒（限的是频率，不是同时几个）"""

    def __init__(self, qps: float) -> None:  # 构造方法，收每秒几个请求
        """qps 是每秒最多发几次；锁和事件循环等第一次用时再建"""
        self._interval = 1.0 / max(float(qps or 0), 0.1)  # 两次请求至少隔多久；防止 QPS 填 0 除零
        self._loop = None  # 记下锁属于哪个事件循环
        self._lock: asyncio.Lock | None = None  # 锁，用到时才建
        self._next = 0.0  # 下一次最早什么时候能发

    async def wait(self) -> None:  # 发请求之前先过这里
        """轮到自己才返回：离上一次发起不到 1/qps 秒就先睡一会儿"""
        loop = asyncio.get_running_loop()  # 取当前事件循环
        if self._loop is not loop:          # 换了事件循环（测试里每个用例一个）就重新建锁
            self._loop, self._lock, self._next = loop, asyncio.Lock(), 0.0  # 循环换了，重新建锁，时间也归零
        async with self._lock:  # 一次只放一个请求排队
            delay = self._next - loop.time()  # 还要等多久
            if delay > 0:  # 还没到时间
                await asyncio.sleep(delay)  # 睡到点再走
            self._next = loop.time() + self._interval  # 算下一个请求最早能发的时间


_GATES: dict[str, RateGate] = {}  # 每个接口一个闸门


def _gate(api: str) -> RateGate:  # 取这个接口的闸门，没有就建
    """这个接口的闸门，第一次用时按 AMAP_QPS 建一个"""
    if api not in _GATES:  # 还没有
        _GATES[api] = RateGate(settings.amap_qps)  # 按配置的 QPS 建一个
    return _GATES[api]  # 交回闸门


def _parse(resp: httpx.Response) -> tuple[dict | None, str]:  # 解析响应，返回数据和错误码
    """(JSON 内容, infocode)；返回的是图片时两个都是空的"""
    if "json" not in resp.headers.get("content-type", ""):  # 不是 JSON，比如图片
        return None, ""  # 没有数据和错误码
    try:  # 可能解析失败
        data = resp.json()  # 解析 JSON
    except Exception:  # 解析失败
        return None, ""  # 当成没有
    return data, str(data.get("infocode") or "")  # 交回数据和 infocode


async def _send(client: httpx.AsyncClient, api: str, url: str, params: dict,  # 唯一真正发请求的地方：过闸门、发请求、被限流就重发
                retries: int) -> httpx.Response | None:  # retries 是最多重发几次
    """过闸门发请求；被限流就等一会儿重发同一个请求。网络出错、重发几次还被限流都返回 None"""
    info = ""  # 记最后一次的错误码
    for attempt in range(retries + 1):  # 第一次加上重发次数
        await _gate(api).wait()  # 先过闸门
        try:  # 网络可能出错
            resp = await client.get(url, params={**params, "key": settings.amap_api_key})  # key 在这一刻才拼进参数，日志里看不到
        except Exception as exc:  # 网络出错
            AMAP_REQUESTS.labels(api, "error").inc()  # 记指标
            app_logger.warning(f"高德请求失败：{api} {type(exc).__name__}")  # 记一条，不带 key
            return None  # 返回 None，调用方当没查到
        data, info = _parse(resp)  # 解析响应
        if info not in _QPS_CODES:  # 不是限流错误
            ok = data is None or str(data.get("status")) == "1"  # 图片或 status=1 都算成功
            AMAP_REQUESTS.labels(api, "ok" if ok else "rejected").inc()  # 记指标
            if not ok:  # 被拒了，比如 key 不对
                app_logger.warning(f"高德拒绝请求：{api} -> {info} {data.get('info')}")  # 记一条，重发也没用
            return resp  # 交回响应，让调用方看 status
        AMAP_REQUESTS.labels(api, "throttled").inc()  # 被限流了，记指标
        if attempt < retries:  # 还能重发
            await asyncio.sleep(0.5 * (attempt + 1))  # 等一会儿，第二次等得更久
    # 重发完还被拒，记一条
    app_logger.warning(f"高德限流，重发 {retries} 次仍被拒：{api} {params.get('keywords') or ''} -> {info}")
    return None  # 返回 None


async def get_json(client: httpx.AsyncClient, api: str, url: str, params: dict,  # 取 JSON 接口的数据
                   retries: int = 2) -> dict | None:  # retries 是最多重发几次
    """调一个返回 JSON 的接口。拿不到（网络错、一直被限流）返回 None；高德拒绝的照样返回，调用方看 status"""
    resp = await _send(client, api, url, params, retries)  # 发请求
    if resp is None:  # 失败了
        return None  # 返回 None
    data, _ = _parse(resp)  # 解析响应
    return data  # 交回数据


async def get_image(client: httpx.AsyncClient, api: str, url: str, params: dict,  # 取图片接口的内容
                    retries: int = 2) -> tuple[bytes, str] | None:  # retries 是最多重发几次
    """调一个返回图片的接口，返回 (图片字节, content-type)；拿到的不是图片就返回 None"""
    resp = await _send(client, api, url, params, retries)  # 发请求
    ctype = resp.headers.get("content-type", "") if resp is not None else ""  # 取响应类型
    if resp is None or not ctype.startswith("image/"):  # 失败了，或者返回的不是图片
        return None  # 返回 None
    return resp.content, ctype  # 交回图片字节和类型