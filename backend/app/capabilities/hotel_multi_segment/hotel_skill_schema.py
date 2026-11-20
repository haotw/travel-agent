"""多段住宿卡片的数据结构（skill_name = hotel_multi_segment）

字段名和前端一一对应，不能改名：
  查询用的每一段  HotelSegmentInput：{city, checkInDate, checkOutDate, guestCount, priceLevel}
                  有几座城就有几段，不写死
  发给前端的      HotelMultiSegmentPayload：{skill_name, segments[{segment_id, city, checkInDate, checkOutDate,
                  guestCount, priceLevel, mode, hotel_list[], brand_list[]}]}
  前端提交的      HotelMultiSegmentSubmitPayload：{skill_name, segments[{segment_id, mode, hotel_id, brand_id}]}

两种模式，每一段单独决定，按后端解析的结果自动选：
  - mode="hotel"：这一段查到了真实门店，前端显示门店让用户选一家
  - mode="brand"：这一段查不到实时报价，前端显示连锁品牌让用户选一个（上面加一句提示）
  每段里 hotel_list 和 brand_list 只会有一个不是空的。

候选编号在一段里唯一，格式是 {segment_id}-{序号}，比如 h1-1（第 1 段第 1 家门店）、b2-3（第 2 段第 3 个品牌）。
几段之间不撞号，提交时一律认这个编号。

这里只管查酒店、解析、拼数据，不自己做 MCP 服务，也不做推荐排序和预算计算；
提交时只核对段在不在、模式对不对、编号是不是候选里的、每段都选了没有，不检查日期，也不管库存和支付
"""
from typing import Literal  # Literal 只允许固定几个取值

from pydantic import BaseModel, ConfigDict, Field, field_serializer  # 从 pydantic 拿 BaseModel、ConfigDict、Field

# 卡片的名字（payload 的第一个字段，前端按它找到对应的组件）
HOTEL_MULTI_SEGMENT_SKILL = "hotel_multi_segment"

# 每一段的模式：hotel = 真实门店；brand = 查不到报价时给的连锁品牌
HotelMode = Literal["hotel", "brand"]


class HotelOption(BaseModel):  # 定义数据模型 HotelOption，pydantic 帮着校验字段
    """发给前端的一家门店（hotel_list 里的一项）；字段名和前端一字不差"""

    # 门店候选唯一标识，多段下发时按段内序号生成：h1-1 / h2-3 …：必填，没有默认值
    hotel_id: str = Field(description="门店候选唯一标识，多段下发时按段内序号生成：h1-1 / h2-3 …")
    # 酒店门店名称，如 尚客优酒店（石家庄长安区谈固北大街店）：必填，没有默认值
    hotelName: str = Field(description="酒店门店名称，如 尚客优酒店（石家庄长安区谈固北大街店）")
    totalPrice: float = Field(description="住宿总价（元），整个入住期间合计")  # 住宿总价（元），整个入住期间合计：必填，没有默认值
    pricePerNight: float = Field(description="每晚单价（元/晚）")  # 每晚单价（元/晚）：必填，没有默认值
    starRating: float = Field(description="评分 / 星级，如 2.0 / 4.5")  # 评分 / 星级，如 2.0 / 4.5：必填，没有默认值
    address: str = Field(description="门店地址（含城区）")  # 门店地址（含城区）：必填，没有默认值

    @field_serializer("totalPrice", "pricePerNight")  # 自定义字段 totalPrice 输出时的样子
    def _serialize_price(self, value: float) -> int | float:  # 定义方法 _serialize_price：收 value，返回 int | float
        """整数价格去掉小数（302.0 → 302），免得前端显示 ¥302.0（返回值要是 int 或 float）"""
        return int(value) if float(value).is_integer() else float(value)  # 返回：这个值 转成小数 是整数时取前一个，否则取后一个


class HotelBrand(BaseModel):  # 定义数据模型 HotelBrand，pydantic 帮着校验字段
    """发给前端的一个连锁品牌（brand_list 里的一项，查不到实时报价时用）"""

    # 品牌候选唯一标识，多段下发时按段内序号生成：h2-1 / b2-3 …：必填，没有默认值
    brand_id: str = Field(description="品牌候选唯一标识，多段下发时按段内序号生成：h2-1 / b2-3 …")
    brandName: str = Field(description="品牌名称，如 如家 / 汉庭 / 7 天")  # 品牌名称，如 如家 / 汉庭 / 7 天：必填，没有默认值


class HotelSegmentInput(BaseModel):  # 定义数据模型 HotelSegmentInput，pydantic 帮着校验字段
    """查询用的一段住宿（有几座城就有几段，不写死）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    city: str = Field(description="该段住宿城市中文名，如 石家庄")  # 该段住宿城市中文名，如 石家庄：必填，没有默认值
    checkInDate: str = Field(description="该段入住日期 YYYY-MM-DD")  # 该段入住日期 YYYY-MM-DD：必填，没有默认值
    checkOutDate: str = Field(description="该段离店日期 YYYY-MM-DD（住 N 晚 = 离店-入住）")  # 该段离店日期 YYYY-MM-DD（住 N 晚 = 离店-入住）：必填，没有默认值
    guestCount: int = Field(default=1, ge=1, description="入住人数（成人），默认 1")  # 入住人数（成人），默认 1：默认 1，最小 1
    priceLevel: str = Field(  # 房型档位（经济型 / 舒适型 / 星级酒店 / 民宿 / 青年旅社）：默认 「经济型」
        # 参数：default、description
        default="经济型", description="房型档位（经济型 / 舒适型 / 星级酒店 / 民宿 / 青年旅社）"
    )  # Field 的参数写完了
    priceMin: float | None = Field(default=None, ge=0, description="每晚最低价硬条件")
    priceMax: float | None = Field(default=None, ge=0, description="每晚最高价硬条件")
    starMin: float | None = Field(default=None, ge=0, le=5, description="最低星级/评分硬条件")
    starMax: float | None = Field(default=None, ge=0, le=5, description="最高星级/评分硬条件")
    sortPreference: Literal["default", "cheaper", "better"] = Field(
        default="default", description="相对重选的排序偏好"
    )
    excludedHotels: list[str] = Field(default_factory=list, description="必须排除的当前门店名")
    requiredTags: list[str] = Field(default_factory=list, description="酒店数据源支持的硬标签")
    criteriaLabel: str = Field(default="", description="当前生效条件的用户可读说明")


class HotelMultiSegmentItem(BaseModel):  # 定义数据模型 HotelMultiSegmentItem，pydantic 帮着校验字段
    """发给前端的一段住宿（segments 里的一项）：自带 mode，hotel_list 和 brand_list 只有一个有内容"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    segment_id: str = Field(description="段唯一标识，按入参顺序生成：h1 / h2 / h3 …")  # 段唯一标识，按入参顺序生成：h1 / h2 / h3 …：必填，没有默认值
    city: str = Field(description="该段住宿城市")  # 该段住宿城市：必填，没有默认值
    checkInDate: str = Field(description="该段入住日期 YYYY-MM-DD")  # 该段入住日期 YYYY-MM-DD：必填，没有默认值
    checkOutDate: str = Field(description="该段离店日期 YYYY-MM-DD")  # 该段离店日期 YYYY-MM-DD：必填，没有默认值
    guestCount: int = Field(description="入住人数")  # 入住人数：必填，没有默认值
    priceLevel: str = Field(description="房型档位，如 经济型")  # 房型档位，如 经济型：必填，没有默认值
    criteriaLabel: str = Field(default="", description="当前生效筛选条件")
    candidate_version: int = Field(default=1, ge=1, description="该城市候选版本；重查后递增")
    queryStatus: Literal["ok", "no_match", "query_failed", "unavailable"] = Field(
        default="ok", description="查询结果类型；无匹配与数据源失败必须区分"
    )
    queryMessage: str = Field(default="", description="该城市无候选时的准确原因")
    mode: HotelMode = Field(  # 该段渲染模式：hotel=真实门店列表：必填，没有默认值
        description='该段渲染模式：hotel=真实门店列表；brand=品牌兜底列表（实时报价不可用）'  # 字段说明，文档和模型都看它：「该段渲染模式：hotel=真…」
    )  # Field 的参数写完了
    hotel_list: list[HotelOption] = Field(  # 该段门店候选：默认新建一个 list
        default_factory=list, description='该段门店候选；mode="brand" 时恒为空数组'  # 参数：default_factory、description
    )  # Field 的参数写完了
    brand_list: list[HotelBrand] = Field(  # 该段品牌候选：默认新建一个 list
        default_factory=list, description='该段品牌候选；mode="hotel" 时恒为空数组'  # 参数：default_factory、description
    )  # Field 的参数写完了


class HotelMultiSegmentPayload(BaseModel):  # 定义数据模型 HotelMultiSegmentPayload，pydantic 帮着校验字段
    """发给前端的完整卡片数据（segments 有几项，前端就显示几步）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    skill_name: Literal["hotel_multi_segment"] = HOTEL_MULTI_SEGMENT_SKILL  # 字段 skill_name：默认 HOTEL_MULTI_SEGMENT_SKILL
    segments: list[HotelMultiSegmentItem] = Field(  # 全部住宿段，顺序与入参 segments 完全一致：默认新建一个 list
        default_factory=list, description="全部住宿段，顺序与入参 segments 完全一致"  # 参数：default_factory、description
    )  # Field 的参数写完了

class HotelSubmitSelection(BaseModel):  # 定义数据模型 HotelSubmitSelection，pydantic 帮着校验字段
    """前端提交的一段选择（选一家门店，或者选一个品牌）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    segment_id: str = Field(description="段标识，必须存在于下发 payload 的 segments 中")  # 段标识，必须存在于下发 payload 的 segments 中：必填，没有默认值
    # 该段模式，必须与下发 payload 一致：默认 「hotel」
    mode: HotelMode = Field(default="hotel", description="该段模式，必须与下发 payload 一致")
    hotel_id: str = Field(default="", description='mode="hotel" 时必填，如 h1-1')  # mode="hotel" 时必填，如 h1-1：默认 空字符串
    brand_id: str = Field(default="", description='mode="brand" 时必填，如 b2-1')  # mode="brand" 时必填，如 b2-1：默认 空字符串
    candidate_version: int = Field(default=1, ge=1, description="提交时看到的候选版本")


class HotelMultiSegmentSubmitPayload(BaseModel):  # 定义数据模型 HotelMultiSegmentSubmitPayload，pydantic 帮着校验字段
    """前端提交的全部选择（每段都选好以后一次提交）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    skill_name: Literal["hotel_multi_segment"] = HOTEL_MULTI_SEGMENT_SKILL  # 字段 skill_name：默认 HOTEL_MULTI_SEGMENT_SKILL
    segments: list[HotelSubmitSelection] = Field(  # 全部住宿段的选中结果，顺序不限（后端按 segment_id 归位）：必填，没有默认值
        description="全部住宿段的选中结果，顺序不限（后端按 segment_id 归位）"  # 字段说明，文档和模型都看它：「全部住宿段的选中结果，顺序不…」
    )  # Field 的参数写完了


class HotelMultiSegmentSubmitResult(BaseModel):  # 定义数据模型 HotelMultiSegmentSubmitResult，pydantic 帮着校验字段
    """提交的核对结果（只核对内容对不对，不检查日期）"""

    ok: bool = Field(description="全部段校验通过为 True")  # 全部段校验通过为 True：必填，没有默认值
    code: str = Field(  # 结果码：OK / NO_PAYLOAD / EMPTY_SELECTION：必填，没有默认值
        description=(  # description：字段说明，文档和模型都看它，内容在下面
            # 传 「结果码：OK / NO_PA…」
            "结果码：OK / NO_PAYLOAD / EMPTY_SELECTION / INVALID_PAYLOAD / SEGMENT_NOT_FOUND / "
            "MODE_MISMATCH / MISSING_HOTEL_ID / MISSING_BRAND_ID / HOTEL_NOT_FOUND / "  # 文字接上一行（相邻字符串 Python 会自动拼起来）
            "BRAND_NOT_FOUND / INCOMPLETE / STALE_CANDIDATE / STEP_MISMATCH"  # 文字接上一行（相邻字符串 Python 会自动拼起来）
        )  # 括号收尾
    )  # Field 的参数写完了
    msg: str = Field(description="面向 Agent 的中文说明")  # 面向 Agent 的中文说明：必填，没有默认值
    accepted: list[HotelSubmitSelection] = Field(  # 校验通过的选中项（原样回显）：默认新建一个 list
        default_factory=list, description="校验通过的选中项（原样回显）"  # 参数：default_factory、description
    )  # Field 的参数写完了
    # 每段选中的文字（比如「石家庄（09-20 至 09-22）：尚客优酒店 151元/晚」）：
    # 提交成功后接口用它拼一句"用户消息"，接着跑行程步，所以要带出去
    texts: list[str] = Field(
        default_factory=list, description="已选定各段的展示文本，按行程段顺序排列"  # 参数：default_factory、description
    )  # Field 的参数写完了
    # 每段选中的每晚房价（城市 → 元/晚），和 texts 一起算出来：
    # texts 给人看，prices 给代码算，预算就不用再从"358元/晚"这串字里抠数字。
    # 给品牌的那几段没有实时报价，就不出现在这里（"没有价格"和"0 元"要分得开）
    prices: dict[str, float] = Field(
        # 参数：default_factory、description
        default_factory=dict, description="已选定各段的每晚房价（城市 → 元/晚）；品牌兜底段不计入"
    )  # Field 的参数写完了
    # 提交以后状态机实际走到了哪一步（food_planning / itinerary_generation）：
    # 接口按它挑接下来那句提示语（住宿已确认，正在生成行程报告），免得说的和界面对不上
    next_step: str = Field(default="", description="落库后状态机推进到的下一步骤")


__all__ = [  # 声明这个模块对外公开哪些名字
    "HOTEL_MULTI_SEGMENT_SKILL",  # 一项：「HOTEL_MULTI_SEGM…」
    "HotelMode",  # 一项：「HotelMode」
    "HotelSegmentInput",  # 一项：「HotelSegmentInpu…」
    "HotelMultiSegmentItem",  # 一项：「HotelMultiSegmen…」
    "HotelMultiSegmentPayload",  # 一项：「HotelMultiSegmen…」
    "HotelSubmitSelection",  # 一项：「HotelSubmitSelec…」
    "HotelMultiSegmentSubmitPayload",  # 一项：「HotelMultiSegmen…」
    "HotelMultiSegmentSubmitResult",  # 一项：「HotelMultiSegmen…」
    "HotelOption",  # 一项：「HotelOption」
    "HotelBrand",  # 一项：「HotelBrand」
]  # 列表写完了
