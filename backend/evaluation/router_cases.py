"""意图路由评测数据集

每条用例：(消息, 最近对话历史, 期望 planning, 用例说明)
额外可选字段：
- expect_empty_skills=True 表示"技能必须为空"（仅闲聊用）——路由已不再产生技能预测，这条恒成立；
- channel 是期望最终走哪条通道（direct/weather/lookup/express/agent/chat），空字符串表示不检查。
  通道评测用它算"通道命中率"；planning 评测不看这个字段。

history 采用**线上真实格式**（"role: content"，role 为 user/assistant、半角冒号），
与 chat_contract_service 拼接口径一致，避免评测输入失真。

用例为强类型 RouterCase（extra="forbid"）：字段写错在导入期即报错，杜绝断言静默失效。
来源：把开发期踩过的路由 bug 沉淀为回归用例（对照 app/agents/routers/chat_router.py 与 app/services/turn_plan.py）：
- 需求收集中的短回答（"杭州"/"2人"）曾被误判闲聊 → history 上下文续接规则（③ 组）
- 纯问候/闲聊误入规划通道 → planning 必须为 False（① 组）
- 明确规划/查询请求 → planning=True（② 组）
- 路由改成纯文本单行协议后，skills 不再预测（字段保留只为兼容）
"""
from pydantic import BaseModel, ConfigDict, Field  # 从 pydantic 拿 BaseModel、ConfigDict、Field

# 一段典型的"粘贴进来的攻略"，用来测超长输入（乘几遍就上千字）
_PASTE = ("上海外滩：万国建筑群，夜景最佳，建议傍晚去；南京路步行街人多，注意随身物品；"
          "豫园门票 40 元，旺季要提前预约；城隍庙小吃偏贵。苏州园林：拙政园 70 元，留园 55 元，"
          "建议早上开门就进；平江路适合慢慢逛。杭州西湖：断桥人多，建议清晨去；灵隐寺要另买香花券。")


class RouterCase(BaseModel):  # 定义数据模型 RouterCase，pydantic 帮着校验字段
    """单条路由评测用例（强类型；字段拼错/类型不符在导入期即报错）"""

    model_config = ConfigDict(extra="forbid")  # 模型配置：多余字段直接报错

    msg: str  # 提示：必填
    history: list[str] = Field(default_factory=list)     # 线上格式 "role: content"
    planning: bool  # 字段 planning：必填
    skills: list[str] = Field(default_factory=list)      # 期望命中的技能任一；空=不检查
    expect_empty_skills: bool = False                    # True=技能必须为空
    channel: str = ""                                    # 期望通道；空=这条不参与通道评测
    note: str  # 字段 note：必填
    form: dict | None = None                             # 前端表单；非空时分流器不判语义，直接按表单定通道


CASES: list[RouterCase] = [  # CASES 是一个列表，内容在下面
    # ===== ① 闲聊/问候：planning 必须为 False，技能必须为空（expect_empty_skills）=====
    RouterCase(msg="你好呀", planning=False, expect_empty_skills=True, channel="chat", note="纯问候"),
    RouterCase(msg="今天天气不错啊", planning=False, expect_empty_skills=True, channel="chat", note="日常闲聊"),
    RouterCase(msg="你会做什么？", planning=False, expect_empty_skills=True, channel="chat", note="询问能力"),
    # ===== ②a 明确规划：planning=True 且预选规划技能 =====
    RouterCase(msg="帮我规划一次杭州3日游，2个大人", planning=True,  # 一项：RouterCase，展开在下面
               channel="agent", note="明确规划请求"),
    # ===== ② 单项查询：技能照常执行，但不进入规划流程（实测路由器语义：planning=False）=====
    RouterCase(msg="查一下明天杭州的天气", planning=False,  # 一项：RouterCase，展开在下面
               channel="weather", note="天气单项查询"),
    RouterCase(msg="帮我查上海到杭州的高铁票", planning=False,  # 一项：RouterCase，展开在下面
               channel="direct", note="高铁单项查询"),
    RouterCase(msg="杭州有哪些酒店推荐", planning=False,  # 一项：RouterCase，展开在下面
               channel="lookup", note="酒店单项查询（lookup 通道，网页搜索）"),
    RouterCase(msg="帮我查上海到北京的航班", planning=False,  # 一项：RouterCase，展开在下面
               channel="direct", note="航班单项查询"),
    RouterCase(msg="杭州有什么好吃的推荐", planning=False,  # 一项：RouterCase，展开在下面
               channel="lookup", note="美食单项查询"),
    RouterCase(msg="从杭州东站怎么到西湖", planning=False,  # 一项：RouterCase，展开在下面
               channel="chat", note="导航单项查询"),
    RouterCase(msg="杭州有什么值得去的景点", planning=False,  # 一项：RouterCase，展开在下面
               channel="lookup", note="景点/攻略单项查询"),
    # ===== ③ 需求收集中的回答（历史 bug 高发区）：有 history 续接必须 planning=True =====
    RouterCase(msg="杭州", history=["assistant: 请问您想去哪里旅游？"],  # 一项：RouterCase，展开在下面
               planning=True, channel="agent", note="答目的地（曾误判闲聊）"),
    RouterCase(msg="2个大人1个小孩", history=["assistant: 请问几个人出行？"],  # 一项：RouterCase，展开在下面
               planning=True, channel="agent", note="答人数"),
    RouterCase(msg="预算3000左右", history=["assistant: 请问您的预算是多少？"],  # 一项：RouterCase，展开在下面
               planning=True, channel="agent", note="答预算"),
    # 一项：RouterCase，展开在下面
    RouterCase(msg="高铁吧", history=["assistant: 您想坐什么交通？", "user: 高铁或自驾犹豫"],
               planning=True, channel="agent", note="选交通方式"),
    RouterCase(msg="特色美食", history=["assistant: 您对哪种餐饮类型感兴趣？"],  # 一项：RouterCase，展开在下面
               planning=True, channel="agent", note="选餐饮类型"),
    # 一项：RouterCase，展开在下面
    RouterCase(msg="可以，就这样", history=["assistant: 已为您生成杭州3日游行程，是否确认？"],
               planning=True, channel="agent", note="确认行程"),
    RouterCase(msg="把第三天换成西湖", history=["assistant: 已为您生成杭州3日游行程"],  # 一项：RouterCase，展开在下面
               planning=True, channel="agent", note="修改行程"),
    # ===== ③负例：有 history 但仍是非规划（防"见 history 就判 planning"过拟合）=====
    RouterCase(msg="哈哈你真有意思", history=["assistant: 你好呀，我是您的旅行助手"],  # 一项：RouterCase，展开在下面
               planning=False, expect_empty_skills=True, channel="chat", note="有历史仍闲聊"),
    RouterCase(msg="谢谢你", history=["assistant: 祝您旅途愉快！"],  # 一项：RouterCase，展开在下面
               planning=False, expect_empty_skills=True, channel="chat", note="致谢非规划"),
    # ===== ④ 表单清单场景：一次性完整需求 → planning=True + 规划技能 =====
    # 一项：RouterCase，展开在下面
    RouterCase(msg="我想去苏州旅行，出发地福州，9月20日出发，3天2人，预算人均3000，坐高铁，喜欢文化探索",
               planning=True, channel="agent", note="表单式完整需求"),

    # ===== ⑤ 天气门禁的边界：换说法也得认，随口评价不能认 =====
    RouterCase(msg="明天福州天气怎么样", planning=False, channel="weather", note="天气（历史 bug 里的原话）"),
    RouterCase(msg="去杭州要带伞吗", planning=False, channel="weather", note="天气（口语，不带「天气」二字）"),
    RouterCase(msg="厦门这两天热不热", planning=False, channel="weather", note="天气（口语）"),
    RouterCase(msg="明天上海天气如何，适合去外滩吗", planning=False, channel="weather", note="天气 + 顺带问别的"),
    # ===== ⑥ 直查门禁：交通词 + 日期/查询动词；有行程词就挡回去 =====
    RouterCase(msg="后天北京到上海的航班还有余票吗", planning=False, channel="direct", note="航班（日期+余票）"),
    RouterCase(msg="明天有去杭州的高铁吗", planning=False, channel="direct", note="高铁（日期，无查询动词）"),
    RouterCase(msg="北京到上海的机票多少钱", planning=False, channel="direct", note="机票（「多少」算查询动词）"),
    # ===== ⑦ 单项查询：城市/问法任一即可，改条件的除外 =====
    RouterCase(msg="杭州有什么酒店推荐，干净一点的", planning=False, channel="lookup", note="酒店 + 附加条件"),
    RouterCase(msg="成都晚上有什么好吃的", planning=False, channel="lookup", note="美食（时段词）"),
    RouterCase(msg="西安有哪些景点值得去", planning=False, channel="lookup", note="景点（「哪些」）"),
    RouterCase(msg="推荐个北京的酒店", planning=False, channel="lookup", note="酒店（问法在前）"),
    RouterCase(msg="杭州酒店", planning=False, channel="lookup", note="酒店（只有城市，没问法）"),
    # ===== ⑧ 同时命中两条门禁：按优先级只能走一条 =====
    RouterCase(msg="帮我规划杭州三天，顺便看看天气", planning=True, channel="agent", note="规划优先于天气"),
    RouterCase(msg="明天坐高铁去上海旅游", planning=False, channel="agent", note="交通词+日期，但有「旅游」"),
    RouterCase(msg="查一下高铁票，顺便帮我规划下行程", planning=False, channel="agent", note="有「规划」「行程」，挡回直查"),
    # ===== ⑨ 问候与口语：短问候不能进规划，问候+需求要进 =====
    RouterCase(msg="嗨，在吗", planning=False, expect_empty_skills=True, channel="chat", note="口语问候"),
    RouterCase(msg="谢谢啦", planning=False, expect_empty_skills=True, channel="chat", note="口语致谢（带语气词）"),
    RouterCase(msg="你好，帮我看看杭州三天怎么玩", planning=True, channel="agent", note="问候 + 需求"),
    RouterCase(msg="杭洲有什么好玩的", planning=False, channel="lookup", note="错别字城市名，靠问法进 lookup"),
    # ===== ⑩ 表单：有表单不判语义，按勾选直接定通道 =====
    RouterCase(msg="表单提交", planning=True, channel="express", note="表单勾了全程自动确认",
               form={"auto_confirm": True}),
    RouterCase(msg="表单提交", planning=True, channel="agent", note="表单未勾自动确认",
               form={"auto_confirm": False}),

    # ===== ⑪ 混合输入：英文 / 拼音 / 错别字 / 整段粘贴 =====
    RouterCase(msg="帮我规划 Shanghai 三天，2 个人", planning=True, channel="agent", note="中英混说"),
    RouterCase(msg="shanghai 有什么好吃的", planning=False, channel="lookup", note="英文城市名 + 中文问法"),
    RouterCase(msg="苏洲有什么好玩的", planning=False, channel="lookup", note="错别字城市名"),
    RouterCase(msg=(_PASTE * 12) + "……帮我规划一下杭州三天，2 个人", planning=True,
               channel="agent", note="粘贴整段攻略 + 结尾诉求"),
]  # 列表写完了
