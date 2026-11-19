"""目的地步的回复怎么拼：天数提醒、模型写的城市介绍、代码查的天气、结尾那句问话

执行器负责查天气、算天数，这里只管"放在哪"。全是纯函数（文字进、文字出），可以单独拿例子测
（tests/test_destination_reply.py）。

以前天气块一律接在回复最后，多城时每座城一个 `### 城市` 标题。模型按提示词也给每座城写了 `### 城市` 介绍，
拼出来就是两遍"### 上海"：前面是介绍，后面是天气，用户要来回对着看。现在天气放进那座城自己的介绍里，
找不到那座城的介绍时才按老办法接在最后
"""
import re  # re：认标题、列表、多余空行

WEATHER_SOURCE = "（数据来源：高德天气）"  # 天气来源说明，放在回复最后

# 城市介绍的开头：`### 上海`、`### 1. 上海：魔都`、`**上海**：外滩……`
_NUMBER_PREFIX_RE = re.compile(r"^[\d一二三四五六七八九十]+\s*[.、．)）]\s*")
# 列表项：`- 外滩：……`、`* 豫园`、`1. 南京路`
_LIST_RE = re.compile(r"^\s*(?:[-*·•]|\d+[.、)])\s+")


def split_tail_question(text: str) -> tuple[str, str]:  # 把最后那句"是否确认"拆出来，拼完再放回最后
    """拆出最后一行的问句（"请问是否确认选择…"、"请问是否按…的顺序游玩？"），天气要插在它前面"""
    lines = (text or "").rstrip().splitlines()  # 按行切开
    if lines and ("是否确认选择" in lines[-1] or lines[-1].strip().startswith("请问")):  # 最后一行是问话
        tail = lines.pop().strip()  # 取出来
        return "\n".join(lines).rstrip(), tail  # 返回正文和问话
    return "\n".join(lines).rstrip(), ""  # 没有问话


def _section_city(line: str, cities: list[str]) -> str | None:  # 这一行是不是某座城的小标题，是就返回城市
    """这一行是不是某座城介绍的开头（标题或加粗开头），是就返回城市名"""
    s = line.strip()  # 去掉首尾空白
    if s.startswith("#"):  # Markdown 标题
        title = s.lstrip("#").strip()  # 去掉井号
    elif s.startswith("**"):  # 或者加粗标题
        title = s[2:]  # 去掉开头的星号
    else:  # 都不是
        return None  # 不是标题
    title = _NUMBER_PREFIX_RE.sub("", title.strip("* ").strip())  # 去掉序号
    return next((c for c in cities if c and title.startswith(c)), None)  # 标题以哪座城开头，就是哪座城


def _section_end(lines: list[str], start: int, stop: int) -> int:  # 找这座城介绍的最后一行，天气要插在这后面
    """一座城的介绍到哪一行为止（天气插在这一行后面）

    - 介绍里有景点列表、列表后面还有别的段落（结尾总结之类）：插在列表后面；
    - 加粗开头、没有列表的一段：到这一段的空行为止；
    - 其他：到下一座城（或下一个标题）之前的最后一行
    """
    region = range(start, stop)  # 这座城的范围
    last = max((k for k in region if lines[k].strip()), default=start)  # 最后一个非空行
    lists = [k for k in region if k > start and _LIST_RE.match(lines[k])]  # 范围里的列表行
    if lists and lists[-1] < last:  # 有列表，而且列表后面还有别的
        return lists[-1]  # 插在列表后面
    if not lists and not lines[start].lstrip().startswith("#"):  # 没列表，也不是井号标题
        k = start  # 从标题开始
        while k + 1 < stop and lines[k + 1].strip():  # 一直往下，到空行为止
            k += 1  # 下一行
        return k  # 这一段的最后一行
    return last  # 其余情况插在最后


def merge_city_weather(body: str, blocks: list[tuple[str, str]]) -> str:  # 把天气块插进各城的介绍里
    """把每座城的天气放进模型写的那座城的介绍里；介绍里找不到这座城的，接在最后

    blocks：[(城市, 这座城的天气文字)]，按城市顺序。接在最后的那几块，城市不止一座时各加一个 `### 城市` 标题。
    数据来源只写一次，放在最后
    """
    if not blocks:  # 没有天气块
        return body  # 原样返回
    lines = (body or "").splitlines()  # 按行切开
    cities = [c for c, _ in blocks]  # 要插天气的城市
    starts: dict[str, int] = {}  # 每座城的标题在第几行
    boundaries: list[int] = []  # 所有标题的位置，算范围用
    for i, ln in enumerate(lines):  # 一行行看
        city = _section_city(ln, cities)  # 是不是某座城的标题
        if city and city not in starts:  # 第一次出现
            starts[city] = i  # 记下位置
        if city or ln.lstrip().startswith("#"):  # 城市标题或普通标题
            boundaries.append(i)  # 都是范围的边界

    after: dict[int, str] = {}           # 第几行后面插哪段天气
    leftover: list[tuple[str, str]] = []  # 找不到介绍的城市
    for city, block in blocks:  # 每座城的天气块
        if city not in starts:  # 模型没写这座城的介绍
            leftover.append((city, block))  # 放到最后
            continue  # 看下一座
        i = starts[city]  # 这座城从第几行开始
        stop = next((b for b in boundaries if b > i), len(lines))  # 到下一个标题为止
        after[_section_end(lines, i, stop)] = block  # 算好插在哪一行

    out: list[str] = []  # 结果放这
    for i, ln in enumerate(lines):  # 一行行写回去
        out.append(ln)  # 先写这一行
        if i in after:  # 这一行后面要插
            out += ["", after[i], ""]  # 插进去，前后留空行
    text = "\n".join(out).strip()  # 拼起来
    tail = [f"### {c}\n{b}" if len(blocks) > 1 else b for c, b in leftover]  # 找不到介绍的城市放最后，多城要带标题
    text = "\n\n".join(p for p in [text, *tail, WEATHER_SOURCE] if p)  # 再加上来源说明
    return re.sub(r"\n{3,}", "\n\n", text)  # 连续空行压成一个


def missing_city_sections(text: str, cities: list[str]) -> list[str]:  # 查哪些城市模型没写介绍
    """哪几座城在回复里没有自己的介绍（没有 `### 城市` 或 `**城市**` 开头的一段）"""
    found = {_section_city(ln, cities) for ln in (text or "").splitlines()}  # 所有标题对应的城市
    return [c for c in cities if c not in found]  # 没出现过的就是漏写的


# 拼目的地回复：提醒语 + 正文加天气 + 最后的问话
def compose_destination_reply(text: str, weather_blocks: list[tuple[str, str]], shortage_note: str = "") -> str:
    """拼出目的地步最终给用户看的回复：天数提醒（有的话）→ 介绍（天气放进各城）→ 结尾问句"""
    body, tail = split_tail_question(text)  # 先把最后那句问话拆出来
    if weather_blocks:  # 有天气块
        body = merge_city_weather(body, weather_blocks)  # 插进各城介绍
    return "\n\n".join(p for p in (shortage_note.strip(), body.strip(), tail) if p)  # 三段用空行连起来，空的跳过