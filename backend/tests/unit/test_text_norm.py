"""输入归一：英文/拼音/错别字 → 中文（纯函数，不联网、不调模型）"""
import pytest

from app.core.intent import detect_intent, named_cities
from app.core.text_norm import normalize


@pytest.mark.parametrize("text,expected", [
    ("Shanghai 3 days 2 people", "上海 3 days 2 people"),   # 英文城市名
    ("plan for beijing", "plan for 北京"),                   # 小写、夹在英文句子里
    ("苏洲有什么好玩的", "苏州有什么好玩的"),                  # 常见错别字
    ("成du 3 天", "成都 3 天"),                              # 中英混打
    ("queren（确认）", "确认"),                              # 拼音 + 括号里的中文
    ("Beijing (北京) 出发", "北京 出发"),                     # 英文 + 括号中文
    ("Shanghai (3 days)", "上海 (3 days)"),                 # 括号里不是中文：只换城市名，不吞括号内容
    ("杭州（西湖）", "杭州（西湖）"),                          # 中文在前，不动
])
def test_normalize(text, expected):
    assert normalize(text) == expected


def test_normalize_keeps_plain_chinese():
    """纯中文原样返回：归一不能把正常句子改坏"""
    s = "帮我查明天上海到杭州的高铁票"
    assert normalize(s) == s


def test_confirm_in_pinyin():
    """「queren（确认）」算确认：不然手动模式下用户确认了流程也不动"""
    assert detect_intent("queren（确认）").is_confirm_reply is True


def test_cities_in_english_and_typo():
    assert named_cities("我想去 shanghai") == ["上海"]
    assert named_cities("苏洲和杭洲") == ["苏州", "杭州"]      # 按出现顺序
    assert named_cities("Shanghai 和 Suzhou 哪个好") == ["上海", "苏州"]
