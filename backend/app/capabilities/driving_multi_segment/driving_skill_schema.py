"""多段自驾卡片的数据结构（skill_name = driving_multi_segment）

字段名和前端一一对应，不能改名：
  查询用的每一段  DrivingLeg：{from, to, travel_date}（自驾可以不带日期）
  发给前端的      DrivingMultiSegmentPayload：{skill_name, segments[{segment_id, from, to, date, ok,
                  distance_km, duration_text, tolls, traffic_lights, summary}]}
  前端提交的      DrivingSubmitPayload：{skill_name, segments[{segment_id}]}

和航班、高铁不一样的地方：
  1. 用户只需确认：每段只给一条高德默认的路线，不能挑策略，只能整批确认（提交时只带 segment_id）；
  2. 什么都不检查：不比较时间先后，不判断路线行不行，也不占位；
  3. 某段查不到、或者城市解析不出坐标和名字，这一段 ok=False（前端显示成灰色），不编数字
"""
from typing import Literal  # Literal 只允许固定几个取值

from pydantic import (  # 从 pydantic 导入下面这些
    AliasChoices,  # AliasChoices 一个字段接受多个别名
    BaseModel,  # BaseModel 定义数据结构，自动校验字段
    ConfigDict,  # ConfigDict 配模型的行为
    Field,  # Field 给字段配默认值、别名和校验规则
)  # 导入写完了

# 卡片的名字（payload 的第一个字段，前端按它找到对应的组件）
DRIVING_MULTI_SEGMENT_SKILL = "driving_multi_segment"


class DrivingLeg(BaseModel):  # 定义数据模型 DrivingLeg，pydantic 帮着校验字段
    """查询用的一段行程（有几段由行程决定，不写死）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    # `from` 是 Python 关键字，所以字段名写成 from_，再起个别名 "from"，JSON 里还是 from
    from_: str = Field(alias="from", description="该段出发城市，如 北京")
    to: str = Field(description="该段到达城市，如 上海")  # 该段到达城市，如 上海：必填，没有默认值
    # 自驾不看发车时刻，日期字段留着，但可以是空的（只是显示，不参与任何检查）
    travel_date: str = Field(
        default="",  # 默认值：空字符串
        validation_alias=AliasChoices("travel_date", "date"),  # 参数 validation_alias 传 建 AliasChoices
        description="该段出行日期 YYYY-MM-DD（自驾可不填，留空即不展示）",  # 字段说明，文档和模型都看它：「该段出行日期 YYYY-MM…」
    )  # Field 的参数写完了


class DrivingSegment(BaseModel):  # 定义数据模型 DrivingSegment，pydantic 帮着校验字段
    """发给前端的一段行程（segments 里的一项）；from 一样用别名"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    segment_id: str = Field(description="段唯一标识，按 legs 顺序生成：s1 / s2 / s3 …")  # 段唯一标识，按 legs 顺序生成：s1 / s2 / s3 …：必填，没有默认值
    from_: str = Field(alias="from", description="该段出发城市")  # 对应 .env 的 from，必填，没有默认值
    to: str = Field(description="该段到达城市")  # 该段到达城市：必填，没有默认值
    date: str = Field(default="", description="该段出行日期 YYYY-MM-DD；未知时留空")  # 该段出行日期 YYYY-MM-DD：默认 空字符串
    ok: bool = Field(  # 该段是否查询成功：默认 False
        default=False,  # 默认值：False
        # 字段说明，文档和模型都看它：「该段是否查询成功（成功即前端…」
        description="该段是否查询成功（成功即前端可继续；失败=false，前端置灰该段并说明原因）",
    )  # Field 的参数写完了
    distance_km: float = Field(default=0, description="驾车总距离（公里）；未解析到时为 0")  # 驾车总距离（公里）：默认 0
    duration_text: str = Field(default="", description="预计耗时 HH:mm；未解析到时留空")  # 预计耗时 HH:mm：默认 空字符串
    # 下面两个字段一直是 0：高德驾车 MCP 不返回过路费和红绿灯数（见 tests/fixtures/mcp_samples/maps_direction_driving）。
    # 字段留着是因为前端在用这个结构，前端确认不显示以后再删；显示出来就是"过路费 0 元"，等于替用户说了不收费
    tolls: float = Field(default=0, description="过路费（元）：数据源不提供，恒为 0，前端不要显示")
    # 红绿灯数：数据源不提供，恒为 0，前端不要显示：默认 0
    traffic_lights: int = Field(default=0, description="红绿灯数：数据源不提供，恒为 0，前端不要显示")
    summary: str = Field(default="", description="关键路段摘要（前几条导航指令）；无则留空")  # 关键路段摘要（前几条导航指令）：默认 空字符串


class DrivingMultiSegmentPayload(BaseModel):  # 定义数据模型 DrivingMultiSegmentPayload，pydantic 帮着校验字段
    """发给前端的完整卡片数据（segments 有几项，前端就显示几步）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    skill_name: Literal["driving_multi_segment"] = DRIVING_MULTI_SEGMENT_SKILL  # 字段 skill_name：默认 DRIVING_MULTI_SEGMENT_SKILL
    segments: list[DrivingSegment] = Field(  # 全部行程段，顺序与入参 legs 完全一致：默认新建一个 list
        default_factory=list, description="全部行程段，顺序与入参 legs 完全一致"  # 参数：default_factory、description
    )  # Field 的参数写完了

class DrivingSubmitSelection(BaseModel):  # 定义数据模型 DrivingSubmitSelection，pydantic 帮着校验字段
    """前端提交的一段确认（没有路线可挑、也没有班次号，所以只要 segment_id）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    segment_id: str = Field(description="段标识，必须存在于下发 payload 的 segments 中")  # 段标识，必须存在于下发 payload 的 segments 中：必填，没有默认值


class DrivingSubmitPayload(BaseModel):  # 定义数据模型 DrivingSubmitPayload，pydantic 帮着校验字段
    """前端提交的全部确认（整批确认，不挑路线）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 模型配置：字段名和别名都认，多余字段直接丢掉

    skill_name: Literal["driving_multi_segment"] = DRIVING_MULTI_SEGMENT_SKILL  # 字段 skill_name：默认 DRIVING_MULTI_SEGMENT_SKILL
    segments: list[DrivingSubmitSelection] = Field(  # 全部段的确认项，顺序不限（后端按 segment_id 归位）：必填，没有默认值
        description="全部段的确认项，顺序不限（后端按 segment_id 归位）"  # 字段说明，文档和模型都看它：「全部段的确认项，顺序不限（后…」
    )  # Field 的参数写完了


class DrivingSubmitResult(BaseModel):  # 定义数据模型 DrivingSubmitResult，pydantic 帮着校验字段
    """提交的核对结果（只核对段在不在、全不全）"""

    ok: bool = Field(description="全部段校验通过为 True")  # 全部段校验通过为 True：必填，没有默认值
    code: str = Field(  # 结果码：OK / EMPTY_SELECTION /：必填，没有默认值
        description=(  # description：字段说明，文档和模型都看它，内容在下面
            "结果码：OK / EMPTY_SELECTION / SEGMENT_NOT_FOUND / INCOMPLETE / NO_PAYLOAD / "  # 传 「结果码：OK / EMPTY…」
            "INVALID_PAYLOAD / STEP_MISMATCH"  # 文字接上一行（相邻字符串 Python 会自动拼起来）
        )  # 括号收尾
    )  # Field 的参数写完了
    msg: str = Field(description="面向 Agent 的中文说明")  # 面向 Agent 的中文说明：必填，没有默认值
    accepted: list[DrivingSubmitSelection] = Field(  # 校验通过的确认项（原样回显）：默认新建一个 list
        default_factory=list, description="校验通过的确认项（原样回显）"  # 参数：default_factory、description
    )  # Field 的参数写完了
    # 每段确认的文字（"北京→上海 自驾 1210.5km 12:30"）：提交成功后接口用它拼一句
    # "用户消息"，接着跑住宿步，所以要带出去
    texts: list[str] = Field(
        default_factory=list, description="已确认各段的展示文本，按行程段顺序排列"  # 参数：default_factory、description
    )  # Field 的参数写完了