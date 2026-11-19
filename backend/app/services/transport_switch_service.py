"""交通方式切换：交通步里用户说"改坐飞机""开车去"时，先把状态改好，再让 Agent 跑

只认用户原话；改成哪种、要不要改，判断规则和三个
flow 发卡片时用的是同一套（高铁 > 航班 > 自驾）
"""
import re  # re：认交通方式和否定词
from typing import Any, Optional  # 类型提示

from app.utils.logger import app_logger  # 全项目共用的日志对象

_TRANSPORT_STEP = "transport_planning"  # 交通步的名字

# 交通方式 → 给人看的名字（改交通方式的提示、换成高铁的说明都用它）
MODE_LABELS = {"train": "高铁", "flight": "航班", "driving": "自驾"}

# 口语说法 → 交通方式。和三个 flow 里的表单词表一样，再加上几种口语说法；用命名分组看是哪种方式
_MODE_RE = re.compile(
    r"(?P<train>高铁|动车|火车|铁路)"  # 高铁的说法
    r"|(?P<flight>飞机|航班|机票|乘机|飞过去)"  # 航班的说法
    r"|(?P<driving>自驾|开车|驾车)"  # 自驾的说法
)  # 正则写完了

# 否定在前面：否定词后面隔着最多 2 个字就是交通方式（"不坐飞机"）
_NEG_BEFORE = re.compile(
    r"(不坐|不乘|不搭|不要|不想|不用|不选|不订|不买|不开|不走|不考虑|"  # 交通方式前面的否定词
    r"别坐|别乘|别订|别选|别开|放弃|取消|拒绝)[^，,。；;！!？?\s]{0,2}$"  # 接上一行，最多隔两个字
)  # 正则写完了
# 否定在后面：交通方式后面隔着最多 2 个字出现否定（"飞机不坐了"）
_NEG_AFTER = re.compile(
    r"^[^，,。；;！!？?\s]{0,2}(没有|没票|没了|不行|不要|不坐|算了|查不到|订不到|买不到|"  # 交通方式后面的否定词
    r"不可用|不方便|不考虑|去不了|到不了|太贵|太慢|太累|太远|取消)"  # 接上一行
)  # 正则写完了

# 卡片提交后，代码拼的那句"用户消息"以这几个字开头，不算用户自己要改交通方式
_SYNTH_PREFIXES = ("我已按卡片", "我已确认全部")


def current_transport_mode(state: dict) -> Optional[str]:  # 现在走的是哪种交通，顺序是高铁、航班、自驾
    """现在用的是哪种交通方式，和发卡片时的判断完全一样（高铁 > 航班 > 自驾）

    直接用三个 flow 的 *_mode_requested，保证改之前、改之后的判断都对得上
    """
    from app.capabilities.driving_multi_segment.driving_flow import driving_mode_requested  # 放函数里 import，免得循环导入
    from app.capabilities.flight_multi_segment.flight_flow import flight_mode_requested  # 放函数里 import
    from app.capabilities.train_multi_segment.train_flow import train_mode_requested  # 放函数里 import
    if train_mode_requested(state):  # 走高铁
        return "train"  # 返回高铁
    if flight_mode_requested(state):  # 走航班
        return "flight"  # 返回航班
    if driving_mode_requested(state):  # 走自驾
        return "driving"  # 返回自驾
    return None  # 都不是


def detect_transport_switch(text: str, current: Optional[str] = None) -> Optional[str]:  # 从原话认用户想换成哪种交通
    """从用户的话里看出他想改成哪种交通方式（只是判断，不读写任何东西）

    规则：
    - 交通方式前后紧挨着否定词，算"不要这种"；
    - 在"要"的那些里，取最后一个和现在不一样的，作为要改成的；
    - 只是重复了现在的方式、或者根本没提交通方式，返回 None，不改
    """
    text = str(text or "").strip()  # 用户原话
    if not text or text.startswith(_SYNTH_PREFIXES):  # 空的，或者是代码拼的话
        return None  # 不算要换
    positives: list[str] = []  # 肯定说要的交通方式
    for m in _MODE_RE.finditer(text):  # 每次命中
        before = text[max(0, m.start() - 6):m.start()]  # 命中前面几个字
        after = text[m.end():m.end() + 8]  # 命中后面几个字
        if _NEG_BEFORE.search(before) or _NEG_AFTER.search(after):  # 前后有否定词，比如"不坐飞机"
            continue  # 跳过
        positives.append(m.lastgroup)  # 记下这种交通
    for mode in reversed(positives):  # 从后往前看，以最后说的为准
        if mode != current:  # 和现在的不一样
            return mode  # 这才算要换
    return None  # 没有要换的


async def switch_transport_mode(agent: Any, config: dict, state: dict, target: str) -> dict:  # 写状态：换交通方式，并清掉交通步的数据
    """把交通方式改成 target（只留这一种），写进状态；返回改完以后的状态

    - transport_types 只放这一种，免得被别的方式的优先级盖过去；
    - 清掉交通步之前选的东西，免得旧方式的结果干扰判断；
    - 只写一次状态，免得几次写入冲突
    """
    from app.tools.rollback_tools import STEP_STATE_FIELDS  # 放函数里 import
    req = dict(state.get("user_requirement") or {})  # 复制一份需求
    req["transport_types"] = [target]  # 交通方式只留新的这一种
    update: dict = {field: None for field in STEP_STATE_FIELDS.get(_TRANSPORT_STEP, [])}  # 清掉交通步的字段
    update["user_requirement"] = req  # 写回需求
    await agent.aupdate_state(config, update)  # 写进状态
    return {**state, **update}  # 把改后的状态返回，这一轮接着用


# 执行换交通方式，成功返回中文名
async def apply_transport_switch(agent: Any, config: dict, state: dict, content: str) -> Optional[str]:
    """交通步开跑前先看一眼：用户要改交通方式的话，先改好状态，再让 Agent 跑

    返回新方式的中文名，用来开头说一声；不在交通步、没要改、或者写状态失败，返回 None。
    写状态失败只记日志，这一轮照常跑
    """
    if (state or {}).get("current_step") != _TRANSPORT_STEP:  # 不在交通步
        return None  # 不处理
    current = current_transport_mode(state)  # 现在的交通方式
    target = detect_transport_switch(content, current)  # 想换成哪种
    if not target:  # 不换
        return None  # 不处理
    try:  # 写状态可能失败
        await switch_transport_mode(agent, config, state, target)  # 写进状态
    except Exception as exc:  # 写失败了
        app_logger.warning(f"⚠️ 交通方式改选落库失败（本轮按原方式继续）：{exc}")  # 记一条，这一轮按原方式继续
        return None  # 返回 None
    app_logger.info(  # 记一条
        # 前后的方式和用户原话
        f"🔀 交通步对话内改选：{current or '未指定'} → {target}（用户原话：{str(content)[:40]}）"
    )  # 日志写完了
    return MODE_LABELS[target]  # 返回中文名，执行器要写进回复


__all__ = [  # 对外公开的名字
    "MODE_LABELS",  # 三种交通的中文名
    "current_transport_mode",  # 现在走哪种
    "detect_transport_switch",  # 认用户想换成哪种
    "switch_transport_mode",  # 写状态
    "apply_transport_switch",  # 执行入口
]  # 列表写完了