"""清理模型回复里漏出来的东西，只剩三种改提示词也挡不住的

1. 协议标记：千问把自带的工具调用格式（✿FUNCTION✿ 之类）写进了正文
2. 工具痕迹：提到工具名（xxx_tool）、复述千问工具调用格式的句子、英文参数行
3. 目的地步模型自己写的天气：天气由代码按行程日期查，模型写的数字是编的（只删那一句，不删整行）

其他情况不需要清理：一轮里中间那几次"我来查一下"之类的话，执行器只取最后一次，用户看不到；
"行程已生成，请在下方查看"这类话以前是提示词让模型说的，提示词已经不这么要求了。

全是纯函数（文字进、文字出），可以单独拿例子来测
"""
import re  # re：清理全靠正则


# ===== 1. 协议标记 + 工具痕迹，成稿以后一起清掉 =====
# 千问自带工具模板的标记：✿FUNCTION✿ / ✿ARGS✿ / ✿RESULT✿ / ✿RETURN✿，后面常跟一个冒号。
# 只去掉标记本身，标记后面的字留着——漏出来的 ✿RETURN✿ 后面跟的就是正式回答，整行删会把回答一起删掉
_LEAK_MARK_RE = re.compile(r"✿[A-Z_]{2,12}✿\s*[:：]?\s*|你可以在回复中插入以下命令[^\n]*")

# 某些模型会把工具调用按 XML 风格写进 content，而不是放进结构化 tool_calls。
# 完整块要整体删除，不能只删标签后留下 query 内容，否则用户仍会看到内部搜索词。
_XML_TOOL_BLOCK_RE = re.compile(r"<tool_call\b[^>]*>.*?</tool_call\s*>", re.IGNORECASE | re.DOTALL)
_XML_TOOL_OPEN_RE = re.compile(r"^\s*<tool_call\b[^>]*>\s*$", re.IGNORECASE)
_XML_TOOL_CLOSE_RE = re.compile(r"^\s*</tool_call\s*>\s*$", re.IGNORECASE)
_XML_TOOL_TAG_LINE_RE = re.compile(
    r"^\s*</?(?:tool_call|function(?:=[^>]*)?|parameter(?:=[^>]*)?)(?:\s[^>]*)?>\s*$",
    re.IGNORECASE,
)

# 千问复述自带工具调用格式时常说的话（全仓库搜过，这些话不在项目的任何提示词里）
_TEMPLATE_SENTENCES = (
    "将json格式结果转换为用户可读的信息",  # 模型复述调用格式时的固定说法
    "只有在收集到足够信息后才能调用工具",  # 同上
    "以如下格式输出",  # 同上
    "请勿修改或删除上方已定义好的函数",  # 同上
    "请确保调用的工具名称和参数正确",  # 同上
    "使用这些工具可以帮助你更好地完成任务",  # 同上
    "请根据你的判断决定是否调用工具",  # 同上
)  # 元组写完了

# 提到工具名（项目里的工具名都以 _tool 结尾）、"我将调用工具"、写在句子里的 JSON 参数
_TOOL_TRACE_RE = re.compile(r"_tool|我将使用以下参数调用|我将调用工具|\[\{")

# 参数行：英文小写开头的参数名加冒号或等号（"- departure_city: 北京"、"date=2026-11-14"），
# 或者以 { / [{ 开头、只有 } ] 的 JSON 行。中文的列表项（"- 杭州：西湖"、"1. G1：09:00 出发"）和网址不会被删
_PARAM_LINE_RE = re.compile(
    # 英文键名加冒号、JSON 的开头和结尾，都算参数行
    r"^[-*·•\d.)\s]*(?!https?:)[a-z_][A-Za-z0-9_]*\s*[:：=]|^\s*(\{|\[\{)|^\s*[}\]]+\s*,?\s*$"
    # 去掉协议标记后只剩一个工具名或参数名（search_travel_info 这种带下划线的），也是模板漏出来的
    r"|^[a-z]+(?:_[a-z0-9]+)+$"
)  # 正则写完了


def _scrub_leak_text(text: str) -> str:  # 清掉协议标记和工具痕迹
    """删掉协议标记和工具痕迹：先按行删，再一句句删提到工具名、复述调用格式的句子；没有就原样返回"""
    if not text:  # 空的
        return text  # 原样返回
    text = _XML_TOOL_BLOCK_RE.sub("", text)
    lines: list[str] = []  # 留下的行放这
    inside_xml_tool = False
    for raw in text.splitlines(keepends=True):  # 按行处理，保留换行符
        if _XML_TOOL_OPEN_RE.match(raw.strip()):
            inside_xml_tool = True
            continue
        if inside_xml_tool:
            if _XML_TOOL_CLOSE_RE.match(raw.strip()):
                inside_xml_tool = False
            continue
        ln = _LEAK_MARK_RE.sub("", raw)  # 先删协议标记，后面的字留着
        if ln != raw and not ln.strip():  # 删完这一行就空了
            continue                                  # 整行都是协议标记
        if _XML_TOOL_TAG_LINE_RE.search(ln.strip()):
            continue                                  # 残留或不完整的 XML 工具标签
        if _PARAM_LINE_RE.search(ln.strip()):  # 是参数行
            continue                                  # 参数行
        lines.append(ln)  # 留下这一行
    sentences = re.split(r"(?<=[。！？!?\n])", "".join(lines))  # 在句末标点后面切，标点留在前一句
    kept = [s for s in sentences  # 只留没有工具痕迹的句子
            if not (_TOOL_TRACE_RE.search(s) or any(h in s for h in _TEMPLATE_SENTENCES))]  # 命中工具痕迹或固定说法的都不要
    return "".join(kept)  # 拼回去


# ===== 3. 目的地步模型自己写的天气 =====
# 天气数字只用代码查的，不用模型说的。命中的那一句删掉，同一行里别的句子（城市、景点、美食）留着。
# 后半截的"请稍等/正在查询"是调工具时说的占位话；天气直查的补答（weather_reply）也用这个函数
_WEATHER_DROP_RE = re.compile(
    r"℃|°C|天气概况|实时天气|天气信息|请稍等|请稍候|我将查询|正在查询|稍后为您"  # 带温度符号、天气字样的句子都要删
)  # 正则写完了

# 按句子切：句号、问号、感叹号、分号。逗号不切——"白天 15℃ 左右，早晚偏凉，建议带外套"是一整句天气，
# 按逗号切会留下没有数据来源的穿衣建议
_SENTENCE_RE = re.compile(r"[^。！？!?；;]*[。！？!?；;]?")

# 删完以后一行里只剩这些（列表符号、标点、空白、加粗符号），这一行也不要了
_EMPTY_LEFT_RE = re.compile(r"^[\s\-*·•>#\d.、:：，,。（）()]*$")


def _strip_weather_sentences(line: str) -> str:  # 只删命中的那句天气，同一行别的内容留着
    """一行里删掉提到天气的句子；整行都是天气就返回空字符串"""
    if not _WEATHER_DROP_RE.search(line):  # 这一行没天气
        return line  # 原样返回
    # 按句切开，只留没天气的句子
    kept = "".join(s for s in _SENTENCE_RE.findall(line) if s and not _WEATHER_DROP_RE.search(s))
    return "" if _EMPTY_LEFT_RE.match(kept) else kept.rstrip()  # 只剩标点就当空行，否则留下


def _strip_model_weather(text: str) -> str:  # 把模型自己写的天气都删掉
    """删掉模型自己写的天气句子，还有调工具时说的占位话

    以前是整行删：模型把一座城的介绍写成一整段（"上海是……。11 月气温 12~19℃。推荐外滩、豫园……"），
    就因为中间提了一句气温，整段介绍跟着没了。现在只删那一句
    """
    out: list[str] = []  # 留下的行放这
    for ln in (text or "").splitlines():  # 一行行处理
        left = _strip_weather_sentences(ln) if ln.strip() else ln  # 空行不用处理
        if ln.strip() and not left.strip():  # 原来有字，现在空了
            continue                                  # 整行都是天气，这一行不要了
        out.append(left)  # 留下这一行
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()  # 连续空行压成一个，去掉首尾空白

