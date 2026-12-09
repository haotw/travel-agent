"""判断用户这句话想干什么：全项目的意图判断都从这里取。

以前这件事散在好几个文件里，每处一张自己的词表，结果同一个词这边认、那边不认
（比如"高铁"在一处算交通词，在另一处不算）。现在词表只有这一份，要加词就改这里。

这里不用模型，就是查词表：意图只有规划、单点查询、闲聊、调整这几种，
真正难的是后面的状态，不是分类本身。以后真要换成模型，也换这一个文件就行。
"""
import re  # re：抠天数、认否定词都靠正则
from dataclasses import dataclass, field  # dataclass 省掉写 __init__；field 给字段配默认值

from app.core.text_norm import normalize  # 英文/拼音/错别字先归一成中文，再进词表

# ===== 词表：要加词、删词只改这里 =====

# 车票相关的词。"高铁""火车"这种光秃秃的说法也要收，用户平时就是这么说的，不会每次都说"高铁票"
TRAIN_OBJECTS = frozenset({
    "高铁票", "火车票", "车票", "动车票", "城际票", "班次", "车次", "余票", "余座",  # 提到这些词，说明在问高铁车票
    "票价", "出发时刻", "到达时刻", "高铁", "动车", "火车", "列车",  # 同上，还包括票价、车型这类说法
})  # 高铁词表写完了
FLIGHT_OBJECTS = frozenset({"航班", "机票", "飞机票", "直飞", "班机", "飞机"})  # 提到这些词，说明在问航班；frozenset 查得快，也改不了
# 天气相关的词。没有这张表的话，"明天福州天气怎么样"会被当成闲聊，交给模型随口编。
# 不带"天气"二字的问法（多少度、冷不冷、要不要带伞）也得收，不然换个说法就漏了。
# 单字"冷、热、雨"不收：会把"冷门景点""热干面""雨季"误判成问天气
WEATHER_OBJECTS = frozenset({
    "天气", "气温", "温度", "降雨", "下雨", "下雪", "台风", "空气质量",  # 提到这些词，说明在问天气
    "多少度", "几度", "冷不冷", "热不热", "冷吗", "热吗", "凉快", "降温", "升温",  # 口语问法也算：冷不冷、几度
    "带伞", "伞", "湿度", "风力", "穿衣", "穿什么", "紫外线", "雾霾", "暴雨",  # 穿什么、带不带伞，其实也是问天气
    "雷阵雨", "晴天", "阴天", "多云", "防晒",  # 天气现象词
})  # 天气词表写完了
# 问天气时顺带还问了别的（"适合去玩吗""有什么推荐"）：命中了才把天气以外的部分交给模型补答。
# 不收单独的"怎么"：「天气怎么样」本身就是最普通的问法
EXTRA_ASK_WORDS = frozenset({
    "适合", "好玩", "值得", "推荐", "要不要", "能不能", "建议",  # 问天气时还带这些词，说明不只是问天气
    "安排", "路线", "门票", "美食", "景点", "必去", "逛街",  # 路线、门票、美食这些也是另外的问题
    "怎么玩", "怎么走", "怎么去", "怎么安排", "怎么办",  # 各种"怎么"的问法
})  # 词表写完了

# ===== 单项信息查询的对象：问信息，不是做行程 =====
# 这三类问题以前会被当成闲聊，交给模型凭记忆答（酒店名、餐厅、景点都可能编）。
# 现在由 lookup 通道代码查网页搜索，带来源直出。
HOTEL_OBJECTS = frozenset({"酒店", "住宿", "民宿", "青旅", "青年旅社", "客栈", "宾馆", "住哪", "住哪里"})
FOOD_OBJECTS = frozenset({"美食", "好吃的", "餐厅", "小吃", "特色菜", "吃什么", "饭馆", "菜馆", "美食街", "夜市"})
ATTRACTION_OBJECTS = frozenset({"景点", "必去", "好玩", "值得去", "打卡", "博物馆", "古镇", "公园", "夜景", "游乐园"})
QUERY_VERBS = frozenset({"查", "搜", "问", "看看", "有没", "还有", "多少"})  # 表示"我要查"的动词，单查车票时才带这些词
# 出现这些词，说明用户要的是做行程，不是查一趟车
PLANNING_NOISE = frozenset({
    "规划", "行程", "攻略", "预算", "人数", "自由行", "安排", "旅行天数",  # 出现这些词，多半是要规划行程，不是单查一趟
    # "玩、旅游"这几个也得收：交通词里有了"高铁"以后，"我想坐高铁去杭州玩，明天的"
    # 既有交通词又有日期词，全靠这几个字把它挡回规划流程
    "玩", "游玩", "怎么玩", "旅游", "旅行",
})  # 词表写完了
# 相对日期和对应的天数偏移。长的放前面，不然"大后天"会先被"后天"匹配走
DAY_OFFSET = (("大后天", 3), ("后天", 2), ("明天", 1), ("明日", 1), ("今天", 0), ("今日", 0))
DATE_WORDS = frozenset(w for w, _ in DAY_OFFSET)  # 从上面那张表里只取词，用来判断有没有提到日期

# 前端表单里"全程交给 AI"那个勾选项的固定文案（比对前先去掉空白）
AUTO_CONFIRM_WORDS = ("全程交给AI自动确认", "无需逐步询问")

# 确认语：整句去掉语气词和标点后由确认词组成才算。"好的，换成G2吧"不算确认
CONFIRM_WORDS = frozenset({
    "满意", "可以", "确认", "确定", "对的", "对", "是的", "是", "嗯",  # 单独说这些词才算确认，"选第二个吧"不算
    "好的", "好", "好嘞", "行", "中", "没问题", "就这样", "就这个", "OK", "ok", "Ok",  # 口语确认也算：好的、行、OK
})  # 确认词表写完了
CONFIRM_TAIL = "。！!…,.，、"  # 确认语后面可能跟的标点，比对之前先去掉

# 句尾常见的语气词：不去掉的话，"好的就这样吧""可以啊"永远匹配不上确认词
_CONFIRM_TRAIL_CHARS = CONFIRM_TAIL + "吧呀啊呢嘛啦哦哈嘞呗"
# 句子里有这些词，说明用户还要改，不是纯确认（"确认换酒店""别去上海"都不算）
_CONFIRM_MODIFY_HINTS = ("换", "改", "不要", "不用", "取消", "除了", "另一个", "不坐", "不去", "别去", "别选", "别住")
# 一句话由这些词（可以重复）组成，才算纯确认。用 fullmatch，避免"可以吗"这种疑问被误判
_CONFIRM_TOKEN = (r"(?:确认|确定|可以|没问题|就这样|就这个|这个|满意|对的|对|好的|好|行|中|嗯|ok|是)")
_CONFIRM_SENTENCE_RE = re.compile(rf"^(?:{_CONFIRM_TOKEN})+$", re.I)


def _is_confirm_reply(raw: str) -> bool:  # 整句是不是一句纯确认
    """去掉句尾语气词和标点后，整句由确认词组成才算

    以前的判断是"整句等于词表里的某个词"：用户说"好的就这样吧""行吧""确认一下"都不算，
    手动模式下明明确认了却放行不了推进工具。现在允许语气词、允许"确认一下"，
    但带修改要求的（"换成G2吧"）仍然不算。
    """
    core = raw.strip().rstrip(_CONFIRM_TRAIL_CHARS).strip()  # 去掉首尾空白和句尾语气词/标点
    core = re.sub(r"一下$", "", core).strip()  # "确认一下"等同于"确认"
    compact = re.sub(r"[\s，,、。！!…~～]+", "", core)  # 去掉中间的逗号、空格
    if not compact:  # 空的
        return False  # 不算
    if any(hint in compact for hint in _CONFIRM_MODIFY_HINTS):  # 还要改东西
        return False  # 不是纯确认
    return compact in CONFIRM_WORDS or bool(_CONFIRM_SENTENCE_RE.fullmatch(compact))  # 词表命中，或整句都是确认词

# 回退意图：phrases 里的说法出现一个就算；pairs 是左边一组词和右边一组词同时出现才算
BACK_INTENT = {
    "destination": {  # 想回到目的地步
        "phrases": ("重新选", "重选", "选别的", "选另一个", "选其他",  # 这些短语出现一个就算
                    "别的地方", "不想去", "选错了", "换一下"),  # 短语没写完，接着列
        "pairs": (((("换", "改"), ("目的地", "城市", "地方")), ((("不去",), ("了",))))),  # 或者两组词同时出现：换/改 + 目的地
    },  # 目的地这组写完了
    "transport": {  # 想回到交通步
        "phrases": ("重新选", "不坐", "不乘", "换一个", "换一下"),  # 这些短语出现一个就算
        "pairs": (((("换", "改", "坐", "乘", "还是"),  # 或者两组词同时出现：换/坐 + 某种交通方式
                    # 第二组词：交通方式的各种叫法
                    ("交通", "高铁", "动车", "火车", "飞机", "航班", "自驾", "驾车", "车")),)),
    },  # 交通这组写完了
    "requirement": {  # 想从头规划
        "phrases": ("重新规划", "从头", "重新来", "重新开始", "全部重来", "重新选"),  # 这些短语出现一个就算
        "pairs": (),  # 这一组不用词对
    },  # 需求这组写完了
}  # 回退词表写完了

def _hit(text: str, words) -> bool:  # 小工具：这段话里有没有词表中的词
    """这句话里有没有出现词表里的任意一个词"""
    return any(w in text for w in words)  # 只要命中一个词就算有，any 找到就停


@dataclass(frozen=True)  # frozen=True：建好就不能改，一个结果不会被谁中途改掉
class UserIntent:  # 一句话的意图结果，后面各处只读不改
    """一句话的意图结果。扫一遍就全算好，用的地方直接读字段，不用各自再查词表"""

    text: str  # 原话，后面还要用
    auto_confirm: bool = False          # 表单勾了"全程交给 AI 自动确认"
    is_confirm_reply: bool = False      # 整句就是一句确认语
    train_object: bool = False          # 提到了车票、车次
    flight_object: bool = False         # 提到了航班、机票
    weather_object: bool = False        # 提到了天气
    hotel_object: bool = False          # 问酒店/住宿
    food_object: bool = False           # 问美食/餐厅
    attraction_object: bool = False     # 问景点/好玩
    extra_ask: bool = False             # 问天气时还顺带问了别的
    query_verb: bool = False  # 有没有"查、问"这类动词
    date_word: bool = False  # 有没有明天、后天这类日期词
    planning_noise: bool = False        # 听起来像要做行程，不是单查一趟
    back: dict = field(default_factory=dict)   # 每一种回退有没有被提到

    @property  # 把方法当属性用，调用不用加括号
    def transport_object(self) -> bool:  # 提到车票或航班都算交通
        """提到了车票或航班"""
        return self.train_object or self.flight_object  # 两边有一个就行

    @property  # 把方法当属性用
    def looks_like_query(self) -> bool:  # 像不像"单查一趟车"
        """像不像"单独查一趟车/一班飞机"：有交通词，再加上动词或日期词，而且不像在做行程

        直查通道就靠这一条放行。交通词收得比较宽，误判的风险由 planning_noise 兜着：
        "明天坐高铁去上海旅游"里有"旅游"，不会被当成查票
        """
        return (self.transport_object  # 必须提到交通
                and (self.query_verb or self.date_word)  # 而且带了查询动词或日期
                and not self.planning_noise)  # 而且听起来不是在规划行程，这样才走直查

    def wants_back(self, key: str) -> bool:  # 有没有提到某一种回退
        """用户有没有说要换 / 改 / 重新选这一项"""
        return bool(self.back.get(key))  # 查字典，没有就当没提

    @property
    def lookup_object(self) -> str | None:  # 单项信息查询问的是哪一类
        """hotel / food / attraction；都不是返回 None"""
        if self.hotel_object:  # 问酒店
            return "hotel"
        if self.food_object:  # 问美食
            return "food"
        if self.attraction_object:  # 问景点
            return "attraction"
        return None  # 都不是


def detect_intent(text: str) -> UserIntent:  # 扫一遍词表，把一句话变成意图结果；不问模型，又快又省钱
    """把一句话扫一遍，返回意图结果。纯字符串比对，不调模型"""
    raw = normalize(str(text or ""))  # 防止传进来 None；先归一（英文/拼音/错别字 → 中文）
    flat = "".join(raw.split())          # 去掉所有空白，比对表单文案用
    back = {}  # 下面算每一种回退有没有被提到
    for key, cfg in BACK_INTENT.items():  # 目的地、交通、需求三种回退挨个算
        # 单独的说法命中就算；不然要"动作词 + 对象词"同时出现
        back[key] = _hit(raw, cfg["phrases"]) or any(
            _hit(raw, left) and _hit(raw, right) for left, right in cfg["pairs"]  # 两组词都命中才算；比如"换"和"目的地"同时出现
        )  # 这一项算完了
    return UserIntent(  # 把所有判断结果打包返回
        text=raw,  # 原话存着
        auto_confirm=_hit(flat, AUTO_CONFIRM_WORDS),  # 表单文案比对：用去掉空白的版本，多个空格也认
        is_confirm_reply=_is_confirm_reply(raw),  # 必须整句都是确认词，带修改要求的不算
        train_object=_hit(raw, TRAIN_OBJECTS),  # 有没有提到车票
        flight_object=_hit(raw, FLIGHT_OBJECTS),  # 有没有提到航班
        query_verb=_hit(raw, QUERY_VERBS),  # 有没有查询动词
        weather_object=_hit(raw, WEATHER_OBJECTS),  # 有没有提到天气
        hotel_object=_hit(raw, HOTEL_OBJECTS),  # 有没有问酒店
        food_object=_hit(raw, FOOD_OBJECTS),  # 有没有问美食
        attraction_object=_hit(raw, ATTRACTION_OBJECTS),  # 有没有问景点
        extra_ask=_hit(raw, EXTRA_ASK_WORDS),  # 有没有顺带问别的
        date_word=_hit(raw, DATE_WORDS),  # 有没有日期词
        planning_noise=_hit(raw, PLANNING_NOISE),  # 听起来像不像规划
        back=back,  # 每种回退的结果
    )  # 意图结果拼完了


# ===== 改天数：从用户原话里算出新天数（只认原话，不认模型传的） =====
# _CN_DIGITS 是一个字典
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"[0-9]{1,2}|[一二两三四五六七八九十]{1,3}"  # 天数的写法：一两位数字，或者一到三个中文数字
# "改成5天""多玩一天""缩短两天"。前面紧挨着"第"或别的数字的不算（"第二天""第十二天"是第几天，不是玩几天）
_DAYS_RE = re.compile(rf"(?<![第0-9一二两三四五六七八九十])(多玩|多待|再玩|再加|增加|延长|加|多|少玩|少待|减少|缩短|减|少)?\s*({_NUM})\s*天")
_DAYS_FIELD_RE = re.compile(rf"天数\s*(?:改|调|变)?\s*(?:成|为|到)?\s*({_NUM})")  # 另一种说法："天数改成 5"
_MORE_DAYS = ("多玩", "多待", "再玩", "再加", "增加", "延长", "加", "多")  # 带这些前缀，天数是加上去
_LESS_DAYS = ("少玩", "少待", "减少", "缩短", "减", "少")  # 带这些前缀，天数是减下来
# 只说了"5天"时，要有这些词才算要改（"3天的预算是多少"不算）
_DAYS_CHANGE_WORDS = ("改", "换成", "调整", "调成", "变成", "变为", "只玩", "就行", "就好")


def _cn_number(s: str) -> int | None:  # 中文数字转整数，转不了返回 None
    """"5""五""两""十二""二十" → 整数，认不出返回 None"""
    if s.isdigit():  # 本来就是阿拉伯数字
        return int(s)  # 直接转
    if "十" in s:  # 带"十"的要拆开算
        head, _, tail = s.partition("十")  # "二十三"拆成"二"、"十"、"三"
        # 十位没写就是 1（十二），个位没写就是 0（二十）
        tens, ones = (_CN_DIGITS.get(head) if head else 1), (_CN_DIGITS.get(tail) if tail else 0)
        return None if tens is None or ones is None else tens * 10 + ones  # 有转不了的字就返回 None，否则算出结果
    return _CN_DIGITS.get(s) if len(s) == 1 else None  # 单个中文数字查表，别的情况不认


def requested_days(text: str, current: int) -> int | None:  # 从用户原话里认"改成几天"，认不出就返回 None
    """用户这句话要把行程改成几天；没说要改返回 None。current 是现在的天数（"多玩一天"要用）

    认三种说法："天数改为 6"；"改成 5 天/只玩 3 天就行"（得有改的意思）；"多玩一天/缩短两天"（在现在的天数上加减）。
    算出来的数不检查合不合法，由调用方按天数下限判断
    """
    raw = str(text or "")  # 防止传进来 None
    m = _DAYS_FIELD_RE.search(raw)  # 先看有没有"天数改成 N"这种明确说法
    if m:  # 有就不用往下猜了
        return _cn_number(m.group(1))  # 把数字转成整数返回
    hits = [(p or "", _cn_number(n)) for p, n in _DAYS_RE.findall(raw)]  # 再找所有"N 天"，连同前面的"多玩、少玩"一起取出来
    hits = [(p, n) for p, n in hits if n]  # 数字转不了的丢掉
    if not hits:  # 一处都没有
        return None  # 那就是没提天数
    prefix, n = hits[-1]  # 一句话提到多次时，以最后一次为准
    if prefix in _MORE_DAYS:  # "多玩 2 天"这种是加
        return current + n if current else None  # 现有天数加上去；不知道现有天数就算了
    if prefix in _LESS_DAYS:  # "少玩 1 天"这种是减
        return current - n if current else None  # 现有天数减下来
    return n if _hit(raw, _DAYS_CHANGE_WORDS) else None  # 光说"5 天"不算，还要带"改、换成"这类词，才认为要改

# ===== 换目的地：从用户原话里取出点名要去的城市 =====
# DEST_WISH_WORDS 存 （「想去」、「要去」、「改去」、「换去」）
DEST_WISH_WORDS = ("想去", "要去", "改去", "换去", "换成", "改成", "换到", "改到", "就去", "还是去", "那去", "去吧")
# 在原来的目的地上加一座，而不是换掉
DEST_ADD_WORDS = ("也想去", "也去", "再加", "加上", "顺便去", "顺便", "再去",
                  "增加", "加到", "加进", "加入", "都去", "一起去", "也要去", "加一站")  # 这一行放 8 项：「增加」 等
# 换掉原来的目的地
DEST_REPLACE_WORDS = ("换成", "换到", "改成", "改去", "换去", "只去", "换掉", "改掉")
# 城市名后面紧跟这些字，说的是城里的地方（"苏州河""天津站""厦门大学"），不是要去这座城
_PLACE_SUFFIX = set("河路街站桥湾港道之机馆园寺塔楼大")
# 城市名后面是方位再加路（"南京东路""重庆南路"）：那是别的城市里的一条路
_ROAD_AFTER_RE = re.compile(r"^[东西南北中]{1,2}[路街道]")
_NEG_CITY_BEFORE = re.compile(r"(不去|不想去|别去|不要去)$")  # 城市前面是这些词，说明不想去
# 城市后面到本小句结束的那一段里有"不去/算了"，也算不想去。
# 以前只往后看 3 个字："上海和苏州都不去了"里的上海看不出来，被当成要去
_NEG_CITY_AFTER = re.compile(r"^.{0,10}?(不去|不想去|别去|不要去|算了|不要了|取消)")
_CLAUSE_END_RE = re.compile(r"^[^，。！？；、,;!?]*")  # 取到本小句结尾（遇到标点就停）
# 代码问了"加进去还是换掉"之后的简短回答。只在确实问过时才认，而且整句就是这些词（"不加了""加个景点"都不算）
_ANSWER_ADD = ("加", "要加", "都要", "都玩", "第一个", "第一种", "前者")
_ANSWER_REPLACE = ("换", "要换", "第二个", "第二种", "后者")  # 回答"换"这一类的说法
_ANSWER_HEAD_RE = re.compile(r"^(?:那就|那|就|好的|好|行|可以|嗯)[，,、\s]*")  # 回答开头的语气词，比对前先去掉
_ANSWER_TAIL_RE = re.compile(r"(?:一下)?[吧呀啊呢哦。！!~～\s]*$")  # 回答结尾的语气词和标点，也去掉
# "第5天""第十二天"：说的是某一天怎么安排，不是整趟行程去哪
_DAY_REF_RE = re.compile(r"第\s*(?:[0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*天")


def pending_answer(text: str) -> str:  # 系统问"加还是换"之后，看用户这句回答的是哪个
    """代码问过"加进去还是换掉"之后，这句话是不是简短的回答：返回 add / replace，不是就返回空字符串"""
    s = _ANSWER_TAIL_RE.sub("", _ANSWER_HEAD_RE.sub("", str(text or "").strip()))  # 先把头尾的语气词都去掉
    return "add" if s in _ANSWER_ADD else "replace" if s in _ANSWER_REPLACE else ""  # 命中加就是 add，命中换就是 replace，都不是返回空


def mentions_day(text: str) -> bool:  # 这句话有没有提"第几天"，说明在改某一天的安排
    """这句话是不是在说某一天（"把第5天改成去石家庄"）"""
    return bool(_DAY_REF_RE.search(str(text or "")))  # 用正则找，找到就是 True


def named_cities(text: str, departure: str = "") -> list[str]:  # 从原话里找出提到的城市，排除否定和误伤
    """用户这句话里点名要去的城市，按出现顺序

    说了不去的（"上海就不去了"）、被更长的城市名包含的（"马鞍山"里的"鞍山"）不算；
    出发城市只有说成"从北京出发""北京出发"时才去掉，"想去北京和天津"里的北京是要玩的
    """
    from app.data.cities import CITY_PROVINCE  # 放在函数里 import：城市表很大，用到时才加载
    raw = normalize(str(text or ""))  # 先归一：shanghai → 上海、苏洲 → 苏州
    found = sorted((raw.find(n), n) for n in CITY_PROVINCE if n in raw)  # 找出原话里出现的城市，按出现位置排好序
    out: list[str] = []  # 下面筛完的城市放这
    for i, n in found:  # 按出现顺序挨个看
        # 被更长的城市名包含就跳过，比如"苏州"里的短名
        if any(m != n and n in m and raw.find(m) <= i < raw.find(m) + len(m) for _, m in found):
            continue  # 跳过这个
        # 后面跟"路、站、河"这些字，说明是地名的一部分，不是城市
        if raw[i + len(n):i + len(n) + 1] in _PLACE_SUFFIX or _ROAD_AFTER_RE.match(raw[i + len(n):i + len(n) + 3]):
            continue  # 跳过这个
        # 前后带"不去、算了"，说明用户不想去。后面只看到本小句结束：
        # "上海和苏州都不去了"两座城都算被否定，"上海，苏州不去"里的上海不算
        _clause = _CLAUSE_END_RE.match(raw[i + len(n):])
        if _NEG_CITY_BEFORE.search(raw[max(0, i - 4):i]) or _NEG_CITY_AFTER.search(
                _clause.group(0) if _clause else ""):
            continue  # 跳过这个
        if departure and n == departure and (f"从{n}" in raw or f"{n}出发" in raw):  # "从北京出发"里的北京是出发地，不是想去的地方
            continue  # 跳过这个
        if n not in out:  # 同一座城只留一次
            out.append(n)  # 加进结果
    return out  # 把筛好的城市交回去


def wants_new_destination(text: str) -> bool:  # 这句话是不是想换目的地，只判断有没有这个意思
    """用户是不是在说要去哪（"想去石家庄""换成厦门""我想换地方了"）；"上海和苏州哪个好"这种比较不算"""
    raw = str(text or "")  # 防止传进来 None
    # 纯否定（"上海就不去了"）是在回退，不是在说要去哪。
    # 不加这条的话，"就不去了"里含「就去」，会被当成"要去"
    if _hit(raw, ("不去", "不想去", "别去", "不要去")) and not (
            _hit(raw, DEST_ADD_WORDS) or _hit(raw, DEST_REPLACE_WORDS)):
        return False
    # 命中想去、想加，或者明确要回目的地步，都算
    return _hit(raw, DEST_WISH_WORDS) or _hit(raw, DEST_ADD_WORDS) or detect_intent(raw).wants_back("destination")