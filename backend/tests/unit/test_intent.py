"""L1：意图词表的纯函数单测

不调模型、不连库、不联网，毫秒级跑完。词表/正则一改，这里先红。
用例写成"期望的业务行为"，不是"当前实现的输出"——当前实现不满足的，就是待修的 bug。
"""
import pytest  # 参数化

from app.core.intent import (
    detect_intent,
    mentions_day,
    named_cities,
    pending_answer,
    requested_days,
    wants_new_destination,
)


# ===== 确认语 =====
# 手动模式下"用户说了确认才放行推进工具"，所以这句判错的代价是：用户确认了，流程不动
@pytest.mark.parametrize("text", [
    "确认", "确定", "好的", "可以", "行", "嗯", "没问题", "就这样",
    "好的就这样吧", "行吧", "确认一下", "可以啊", "对的", "OK", "好嘞",
])
def test_confirm_reply_yes(text):
    assert detect_intent(text).is_confirm_reply is True, f"「{text}」应该算确认"


@pytest.mark.parametrize("text", [
    "好的，换成G2吧",     # 带修改要求，不是纯确认
    "选第二个吧",          # 用户在做选择，不是在说"确认"
    "可以吗",              # 疑问，不是确认
    "这个可以吗",
    "谢谢",
    "不加了",
    "确认换酒店",
    "不确认",
    "不用了",              # 否定 + "了"，不是在确认
    "取消吧",
    "别确认了",
])
def test_confirm_reply_no(text):
    assert detect_intent(text).is_confirm_reply is False, f"「{text}」不该算纯确认"


# ===== 交通对象 / 天气对象 =====
def test_train_object():
    assert detect_intent("帮我查明天上海到杭州的高铁票").train_object is True
    assert detect_intent("杭州有哪些酒店推荐").train_object is False


def test_weather_object_rejects_lookalikes():
    # 单字"冷/热/雨"不能进天气词表，否则"冷门景点""热干面"会被当成问天气
    assert detect_intent("明天杭州天气怎么样").weather_object is True
    assert detect_intent("推荐几个冷门景点").weather_object is False
    assert detect_intent("热干面哪家好吃").weather_object is False


# ===== 直查门禁 =====
def test_looks_like_query():
    # 有交通词 + 有日期/动词，而且没有"玩、旅游"这类规划词 → 单查一趟车
    assert detect_intent("查明天上海到杭州的高铁票").looks_like_query is True
    # 有"玩"，是要做行程，不能被直查抢走
    assert detect_intent("明天坐高铁去上海玩").looks_like_query is False
    # 只有交通词，没有日期也没有查询动词
    assert detect_intent("火车站附近的酒店").looks_like_query is False


def test_planning_noise():
    assert detect_intent("帮我规划杭州3日游").planning_noise is True
    assert detect_intent("明天杭州天气怎么样").planning_noise is False


def test_lookup_objects():
    assert detect_intent("杭州有哪些酒店推荐").lookup_object == "hotel"
    assert detect_intent("杭州有什么好吃的").lookup_object == "food"
    assert detect_intent("杭州有什么值得去的景点").lookup_object == "attraction"
    assert detect_intent("帮我规划杭州3日游").lookup_object is None


# ===== 改天数 =====
@pytest.mark.parametrize("text,current,expected", [
    ("多玩一天", 4, 5),
    ("再玩两天", 3, 5),
    ("缩短两天", 5, 3),
    ("天数改成 3", 4, 3),
    ("只玩 5 天就行", 4, 5),
    ("第二天的安排换一下", 4, None),   # "第二天"是第几天，不是玩几天
    ("3天的预算是多少", 4, None),      # 没说要改
    ("今天天气不错", 4, None),
])
def test_requested_days(text, current, expected):
    assert requested_days(text, current) == expected


# ===== 城市识别 =====
@pytest.mark.parametrize("text,departure,expected", [
    ("上海就不去了，去苏州", "", ["苏州"]),          # 否定的城市不算
    ("南京东路怎么走", "", []),                       # 路名不是城市
    ("从北京出发去天津", "北京", ["天津"]),           # 出发地不算目的地
    ("想去北京和天津", "北京", ["北京", "天津"]),     # 明确说"想去"，出发地也算
    ("马鞍山", "", ["马鞍山"]),                       # 长城市名里的短名不算
    # ===== 否定：说"不去"的城市一律不算 =====
    ("别去上海了", "", []),
    ("不去上海，改去天津", "", ["天津"]),
    ("上海和苏州都不去了", "", []),
    ("不想去北京了", "北京", []),
    ("天津站附近有什么", "", []),                     # 「天津站」是站点，不是要去天津
])
def test_named_cities(text, departure, expected):
    assert named_cities(text, departure) == expected


def test_negation_means_back_not_destination():
    """「上海就不去了」是回退意图，不是"要去上海"：抽取层和回退层不能互相打架"""
    intent = detect_intent("上海就不去了")
    assert intent.wants_back("destination") is True
    assert named_cities("上海就不去了") == []
    assert wants_new_destination("上海就不去了") is False


# ===== "加还是换"的短回答 =====
@pytest.mark.parametrize("text,expected", [
    ("换吧", "replace"),
    ("都要", "add"),
    ("第一个", "add"),
    ("第二个", "replace"),
    ("不加了", ""),
    ("加个景点", ""),      # 整句是"加"才算，带了别的内容不算
])
def test_pending_answer(text, expected):
    assert pending_answer(text) == expected


# ===== 其他 =====
def test_mentions_day():
    assert mentions_day("把第5天改成去石家庄") is True
    assert mentions_day("玩五天") is False


def test_wants_new_destination():
    assert wants_new_destination("想去石家庄") is True
    assert wants_new_destination("上海和苏州哪个好") is False   # 比较，不是要换
