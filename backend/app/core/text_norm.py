"""把用户输入里的英文/拼音/错别字归一成中文，词表只认中文。

为什么单独一层：词表是中文的，用户却会混着打——`Shanghai 3 days 2 people`、
`苏洲`、`queren（确认）`、`成du`。不归一的话这些句子在词表层全空，只能靠模型兜底；
归一之后再进词表，直查/天气/单项查询这些"0 次模型调用"的通道也能接住。

只做"能确定的替换"，不猜语义：换不掉的原样返回，交给后面的模型路由。
"""
import re

# 常见城市的英文/拼音写法 → 中文。只收旅游常去的城市，宁缺毋滥
CITY_ALIASES = {
    "shanghai": "上海", "beijing": "北京", "hangzhou": "杭州", "suzhou": "苏州",
    "chengdu": "成都", "xi'an": "西安", "xian": "西安", "guangzhou": "广州",
    "shenzhen": "深圳", "tianjin": "天津", "nanjing": "南京", "wuhan": "武汉",
    "changsha": "长沙", "qingdao": "青岛", "xiamen": "厦门", "chongqing": "重庆",
    "kunming": "昆明", "dalian": "大连", "sanya": "三亚", "harbin": "哈尔滨",
    "shenyang": "沈阳", "zhengzhou": "郑州", "jinan": "济南", "hefei": "合肥",
    "fuzhou": "福州", "nanchang": "南昌", "guiyang": "贵阳", "nanning": "南宁",
    "lanzhou": "兰州", "taiyuan": "太原", "shijiazhuang": "石家庄", "urumqi": "乌鲁木齐",
    "lhasa": "拉萨", "haikou": "海口", "ningbo": "宁波", "wuxi": "无锡",
}

# 常见错别字 / 中英混打 → 中文。只收"换了不会歧义"的写法
TYPO_ALIASES = {
    "苏洲": "苏州", "杭洲": "杭州", "广洲": "广州", "深镇": "深圳", "天冿": "天津",
    "北亰": "北京", "成du": "成都", "厦men": "厦门", "西an": "西安", "重qing": "重庆",
    "南亰": "南京", "武汉三镇": "武汉",
}

# 英文/拼音词：两边只挡字母，所以"上海shanghai"这种贴着中文的也认
_ALIAS_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(sorted(map(re.escape, CITY_ALIASES), key=len, reverse=True)) + r")(?![A-Za-z])",
    re.I,
)
# "拼音（中文）"：把括号里的中文取出来。括号里不是中文的（"Shanghai (3 days)"）原样保留
_PINYIN_PAREN_RE = re.compile(r"[A-Za-z][A-Za-z'\s]{0,20}\s*[（(]([^）)]{1,12})[）)]")
_HAN_RE = re.compile(r"[\u4e00-\u9fa5]")


def _unwrap_pinyin(m: re.Match) -> str:
    """queren（确认）→ 确认；Shanghai (3 days) → 原样返回"""
    inner = m.group(1)
    return inner if _HAN_RE.search(inner) else m.group(0)


def normalize(text: str) -> str:
    """归一化：英文/拼音城市名、常见错别字、"拼音（中文）"写法 → 中文"""
    s = str(text or "")
    if not s:
        return s
    s = _PINYIN_PAREN_RE.sub(_unwrap_pinyin, s)
    s = _ALIAS_RE.sub(lambda m: CITY_ALIASES[m.group(1).lower()], s)
    for bad, good in TYPO_ALIASES.items():
        s = s.replace(bad, good)
    return s
