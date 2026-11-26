"""高铁 / 航班 / 自驾三个包共用的固定步骤

三个包走的流程一模一样：查全部段 → 发卡片（或自动代选）→ 检查提交 → 记下选了哪一班 → 进入住宿步。
不一样的只是规则：怎么挑一趟最好、选中的那一班怎么写成文字。
所以这里只放流程里那几步固定动作，规则还写在各包自己的 *_flow.py 里，每个包读起来还是完整的
"""
from typing import Any, Awaitable, Callable, NamedTuple, Optional, Sequence  # 类型提示

from app.capabilities.base.common import get_agent_and_state  # 取 Agent 和状态
from app.core.events import ROLE_SKILL_UI, make_event  # 卡片帧
from app.utils.logger import app_logger  # 全项目共用的日志对象

# 交通步之后的几步。提交卡片时状态机已经走到这些步骤，说明这批之前确认过了，直接当成功返回
AFTER_TRANSPORT = {
    "accommodation_planning", "food_planning", "itinerary_generation",  # 交通之后的步骤
    "budget_summarization",  # 预算步
}  # 集合写完了


def mode_requested(state: dict, mode: str, words: set[str]) -> bool:  # 有没有选这种交通：已选定，或表单勾了
    """表单勾了这种交通方式（中文选项、英文枚举都认），或者状态里已经选定了它"""
    if state.get("selected_transport") == mode:  # 已经选定了这种
        return True  # 就是
    # 取表单勾的交通方式，整理成集合
    picked = {str(v).strip() for v in ((state.get("user_requirement") or {}).get("transport_types") or [])}
    return bool(picked & words)  # 和这种交通的说法有交集就算


async def cached_payload(sig_cache, payload_cache, conversation_id: str, sig: str,  # 先查缓存，没有才真的去查
                         # build 是真正查询的函数
                         build: Callable[[], Awaitable[Any]], is_complete: Callable[[Any], bool]) -> Any:
    """同一个会话、同一批段只查一次外部接口；查到的结果值不值得缓存，由各包的 is_complete 决定

    命中缓存时，要顺手把结果也写进提交那边用的缓存。不然用户把段从 A 改成 B 又改回 A，
    卡片上显示的是 A 的候选，提交时却拿 B 的候选去核对：要么一直报"不在候选里"，
    要么 option_id 碰巧一样，按 B 的价格记了账
    """
    cached = sig_cache.get(conversation_id, sig, is_complete=is_complete)  # 查段签名缓存
    if cached is not None:  # 命中了
        payload_cache.store(cached, conversation_id)  # 提交核对要用，也存一份
        return cached  # 直接返回，省一次查询
    payload = await build()  # 真的去查
    sig_cache.store(conversation_id, sig, payload, is_complete=is_complete)  # 查得完整才存进缓存
    return payload  # 交回结果


def push_card(stream: Any, skill_name: str, payload: Any, log_text: str,
              initial_selections: Optional[dict[str, str]] = None) -> None:  # 把卡片推给前端
    """往前端推一张卡片：前端按 skill_name 找到对应组件，把卡片画在聊天里"""
    # 推一帧 skill_ui，by_alias 让 from_ 输出成 from
    content = {"skill_name": skill_name, "data": payload.model_dump(by_alias=True)}
    if initial_selections:
        content["initial_selections"] = dict(initial_selections)
    stream.push(make_event(ROLE_SKILL_UI, content))
    app_logger.info(log_text)  # 记一条


class Ledger(NamedTuple):  # 一批交通的记录
    """每一段选了什么。selections 给行程步用（段 → 车次文字），prices 给预算用（段 → 票价），texts 给人看"""
    selections: dict[str, str]  # 每段选了什么
    prices: dict[str, float]  # 每段多少钱
    texts: list[str]  # 给用户看的文字


# 把每段的选择整理成三份记录
def fill_ledger(legs: Sequence[Any], entries: Sequence[Optional[tuple[str, float]]]) -> Ledger:
    """把每一段选的结果整理成 Ledger

    entries[i] 是第 i 段的 (车次文字, 票价)；None 表示这一段没选上，调用方看到段数不够就不往下走。
    票价不大于 0 就不记：没有真实票价的段让预算那边去估，不能当成免费
    """
    selections: dict[str, str] = {}  # 每段选了什么
    prices: dict[str, float] = {}  # 每段多少钱
    texts: list[str] = []  # 给用户看的文字
    for leg, entry in zip(legs, entries):  # 每段配上它的选择
        if entry is None:  # 这段没选上
            continue  # 跳过
        text, price = entry  # 拆出文字和价格
        key = f"{leg.from_}→{leg.to}"  # 段名
        selections[key] = text  # 记下选择
        if float(price or 0) > 0:  # 有价格
            prices[key] = float(price)  # 记下价格，算预算要用
        texts.append(f"{key} {text}")  # 记下文字
    return Ledger(selections, prices, texts)  # 打包返回


def chosen_entries(legs: Sequence[Any], cached: Any, submitted: Any,  # 把用户提交的 option_id 对回缓存里的候选
                   # 取候选列表和格式化的函数
                   options_of: Callable[[Any], list], fmt: Callable[[Any], str], unavailable: str) -> list:
    """拿前端提交的 option_id 去候选里找到对应的那一班，每段给出 fill_ledger 要的 (车次文字, 票价)

    只按 option_id 找，不按车次号：同一段里车次号可能重复（比如 G1308 有到石家庄和到正定机场两趟），
    按车次号取第一条，可能把错的到达站和票价记下来
    """
    by_id = {seg.segment_id: seg for seg in (cached.segments if cached else [])}  # 缓存的卡片，按段号建索引
    chosen = {item.segment_id: item.option_id for item in submitted.segments}  # 用户每段选的 option_id
    entries: list = []  # 结果放这
    for index in range(len(legs)):  # 按段的顺序看
        sid = f"s{index + 1}"  # 段号
        seg = by_id.get(sid)  # 取这段的卡片数据
        options = list(options_of(seg)) if seg is not None else []  # 这段的候选
        opt = next((o for o in options if o.option_id == chosen.get(sid)), None)  # 找到用户选的那一个
        if opt is not None:  # 找到了
            entries.append((fmt(opt), opt.price))  # 记下文字和价格
        elif seg is not None and not options:  # 这段本来就没候选
            entries.append((unavailable, 0))  # 这段查不到车（卡片上是灰的）：先占个位让用户能提交，票价记 0，预算按估算算
        else:  # 用户选的对不上
            entries.append(None)  # 有车却没选：不占位，有票的段必须选一班
    return entries  # 交回结果


def step_guard(state: dict, result_cls: Any, payload: Any, noun: str) -> Optional[Any]:  # 提交时先看步骤对不对
    """提交卡片前先看状态机在哪一步：只有还在交通步才能提交

    已经过了交通步的（前端连点、重复提交），直接当成功返回；在别的步骤就拒绝。返回 None 表示可以提交
    """
    step = str(state.get("current_step") or "")  # 现在在哪一步
    if step == "transport_planning":  # 还在交通步
        return None  # 放行
    if step in AFTER_TRANSPORT:  # 已经过了交通步，多半是重复提交
        return result_cls(ok=True, code="OK", msg=f"该批{noun}已确认，无需重复提交",  # 告诉前端已经确认过了，不算错
                          accepted=list(payload.segments),  # 带回确认的内容
                          texts=list(state.get("selected_transport_legs") or []))  # 带回已选的文字
    return result_cls(ok=False, code="STEP_MISMATCH",  # 别的步骤不能提交
                      # 提示语
                      msg=f"当前流程步骤为 {step or '未知'}，不在交通确认阶段，无法提交{noun}")


# 把选好的交通写进状态，并进入住宿步
async def commit_legs(conversation_id: str, mode: str, ledger: Ledger, agent_config: tuple = ()) -> None:
    """把每段选的结果写进状态，进入住宿步。agent_config 不传就现取一份（自动代选走这条）

    leg_prices 每次整份覆盖：自驾没有票价，写进去的是空字典。用户从高铁、航班改成自驾时，
    上一次的票价必须清掉，不然预算会多出一笔不存在的车票钱
    """
    agent, config = agent_config or (await get_agent_and_state(conversation_id))[:2]  # 有现成的 Agent 就用，否则新取
    from app.services.state_writer import write_state  # 统一入口：Ambiguous update 有兜底
    await write_state(agent, config, {  # 写进状态
        "leg_selections": ledger.selections,  # 每段选了什么
        "leg_prices": ledger.prices,  # 预算工具直接读这份数字，不用从展示文字里抠价格
        "selected_transport": mode,  # 选定的交通方式
        "selected_transport_legs": ledger.texts,  # 给后面拼正文用的文字
        "current_step": "accommodation_planning",  # 进入住宿步
    })  # 状态更新写完了
