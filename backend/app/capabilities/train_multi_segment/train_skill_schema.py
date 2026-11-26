"""多段高铁卡片的数据结构（skill_name = train_multi_segment）

字段名和前端一一对应，不能改名：
  查询用的每一段  TrainLeg：{from, to, travel_date}
  发给前端的      TrainMultiSegmentPayload：{skill_name, segments[{segment_id, from, to, date, train_list[]}]}
  前端提交的      TrainSubmitPayload：{skill_name, segments[{segment_id, option_id, trainNo}]}

车次号不能当唯一标识：12306 的真实数据里，同一段会有同一个车次、到不同站的两趟
（比如 G1308 08:36，一趟到石家庄、一趟到正定机场），所以选中、核对、记录都认
TrainOption.option_id（= 车次-发车时刻-到达站）。

这里只管查车次、拼候选，不逐段确认、不锁票；不检查时间冲突（不比较到站和发车先后，前端也不检查）；
提交时只核对段和车次在不在候选里
"""
from typing import Literal  # Literal：字段只能是固定值

from pydantic import (  # pydantic 的几样工具
    AliasChoices,  # 一个字段接受多个名字
    BaseModel,  # 定义数据结构
    ConfigDict,  # 配模型的行为
    Field,  # 配字段规则
    field_serializer,  # 自定义输出
)  # 导入写完了

# 卡片的名字（payload 的第一个字段，前端按它找到对应的组件）
TRAIN_MULTI_SEGMENT_SKILL = "train_multi_segment"


class TrainLeg(BaseModel):  # 一段交通的查询参数
    """查询用的一段行程（有几段由行程决定，不写死）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 字段名和别名都认，多余字段丢掉

    # `from` 是 Python 关键字，所以字段名写成 from_，再起个别名 "from"，JSON 里还是 from
    from_: str = Field(alias="from", description="该段出发城市，如 石家庄")
    to: str = Field(description="该段到达城市，如 北京")  # 到达城市
    travel_date: str = Field(  # 乘车日期
        default="",  # 默认空
        validation_alias=AliasChoices("travel_date", "date"),  # 传 travel_date 或 date 都行
        description="该段乘车日期 YYYY-MM-DD；缺省时由 Agent 按行程时序推算后传入",  # 字段说明
    )  # Field 写完了


class TrainOption(BaseModel):  # 一个候选车次，字段名和前端约定好的
    """发给前端的一趟车（train_list 里的一项）；字段名和前端一字不差"""

    trainNo: str = Field(description="车次号，如 D40 / G547 / G1952")  # 车次号
    startTime: str = Field(description="发车时刻 HH:mm")  # 发车时刻
    endTime: str = Field(description="到达时刻 HH:mm")  # 到达时刻
    startStation: str = Field(description="出发站中文名，如 石家庄北")  # 出发站
    endStation: str = Field(description="到达站中文名，如 北京丰台")  # 到达站
    duration: str = Field(description="历时 HH:mm")  # 历时
    price: float = Field(description="票价（元/人），取 seatType 对应席别")  # 票价
    seatType: str = Field(description="座位类型，如 二等座 / 一等座")  # 座位类型
    ticketStatus: str = Field(description="余票状态：有票 / 无票 / 候补 / N张")  # 余票状态
    # 标识字段：同一段里同一个车次号可能有好几趟（12306 的真实数据，
    # 比如 G1308 08:36，一趟到「石家庄」、一趟到「正定机场」），所以选中、核对、记录都认 option_id，
    # 不能拿车次号当标识（不然两趟会被一起勾上，记下来的也会串）
    option_id: str = Field(
        default="",  # 默认空
        # 字段说明
        description="该趟车的段内唯一标识：`车次-发车时刻-到达站`（如 G1308-08:36-正定机场）",
    )  # Field 写完了

    @field_serializer("price")  # 自定义 price 输出时的样子
    def _serialize_price(self, value: float) -> int | float:  # 输出时调用
        """整数票价去掉小数（52.0 → 52），免得前端显示 ¥52.0（返回值要是 int 或 float）"""
        return int(value) if float(value).is_integer() else float(value)  # 整数价格不带小数，前端显示 667 而不是 667.0


class StationOption(BaseModel):
    """12306 返回的真实城市车站。"""
    name: str
    code: str


class TrainSearchCriteria(BaseModel):
    """只作用于当前交通段的查询条件。"""
    from_station_code: str | None = None
    to_station_code: str | None = None
    departure_time_start: str | None = None
    departure_time_end: str | None = None
    seat_type: str = "二等座"


class TrainSegment(BaseModel):  # 一段的卡片数据
    """发给前端的一段行程（segments 里的一项）；from 一样用别名"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 字段名和别名都认，多余字段丢掉

    segment_id: str = Field(description="段唯一标识，按 legs 顺序生成：s1 / s2 / s3 …")  # 段号
    from_: str = Field(alias="from", description="该段出发城市")  # 出发城市，Python 里 from 是关键字，所以写成 from_
    to: str = Field(description="该段到达城市")  # 到达城市
    date: str = Field(description="该段乘车日期 YYYY-MM-DD")  # 乘车日期
    candidate_version: int = Field(default=1, ge=1)
    criteria: TrainSearchCriteria = Field(default_factory=TrainSearchCriteria)
    from_station_options: list[StationOption] = Field(default_factory=list)
    to_station_options: list[StationOption] = Field(default_factory=list)
    query_status: Literal["OK", "QUERY_FAILED", "NO_MATCH", "NO_AVAILABLE_TICKET"] = "OK"
    query_message: str = ""
    queried_at: str = Field(default="", description="这一段的查询时间（本地时间），前端标「查询于 …」")  # 缓存/实时都带
    train_list: list[TrainOption] = Field(  # 候选车次
        default_factory=list,  # 默认空列表
        description="该段候选车次（已按发车时间升序）；查询失败时为空数组，前端置灰该段",  # 字段说明
    )  # Field 写完了
    full_train_list: list[TrainOption] = Field(default_factory=list, exclude=True)


class TrainMultiSegmentPayload(BaseModel):  # 整张高铁卡片
    """发给前端的完整卡片数据（segments 有几项，前端就显示几步）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 字段名和别名都认，多余字段丢掉

    skill_name: Literal["train_multi_segment"] = TRAIN_MULTI_SEGMENT_SKILL  # 卡片名字，只能是这个值
    segments: list[TrainSegment] = Field(  # 全部行程段
        default_factory=list, description="全部行程段，顺序与入参 legs 完全一致"  # 默认空列表
    )  # Field 写完了


class TrainSubmitSelection(BaseModel):  # 用户在一段里选的内容
    """前端提交的一段选择（认 option_id；trainNo 只是显示和记日志用）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 字段名和别名都认，多余字段丢掉

    segment_id: str = Field(description="段标识，必须存在于下发 payload 的 segments 中")  # 段号
    option_id: str = Field(  # 选中的编号，提交只认它
        default="",  # 默认空
        description="选中车次的段内唯一标识（下发 payload 里该趟车的 option_id）；"  # 字段说明
                    "同一车次号可能对应多趟，故以本字段为准",  # 字段说明接上一行
    )  # Field 写完了
    # 车次号，只用来展示
    trainNo: str = Field(default="", description="车次号（随 option_id 一起回显，仅作展示）")
    candidate_version: int = Field(default=1, ge=1)


class TrainSubmitPayload(BaseModel):  # 提交接口的请求内容
    """前端提交的全部选择（每段都选好以后一次提交）"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")  # 字段名和别名都认，多余字段丢掉

    skill_name: Literal["train_multi_segment"] = TRAIN_MULTI_SEGMENT_SKILL  # 卡片名字，只能是这个值
    segments: list[TrainSubmitSelection] = Field(  # 每段选的内容
        description="全部段的选中结果，顺序不限（后端按 segment_id 归位）"  # 字段说明
    )  # Field 写完了


class TrainSubmitResult(BaseModel):  # 提交的结果
    """提交的核对结果（只核对内容对不对，不检查时间）"""

    ok: bool = Field(description="全部段校验通过为 True")  # 有没有通过
    code: str = Field(  # 结果码
        description=(  # 字段说明
            "结果码：OK / EMPTY_SELECTION / SEGMENT_NOT_FOUND / TRAIN_NOT_FOUND / "  # 可能的结果码
            "INCOMPLETE / NO_PAYLOAD / INVALID_PAYLOAD / MISSING_OPTION_ID / STALE_CANDIDATE / STEP_MISMATCH"
        )  # 字段说明写完了
    )  # Field 写完了
    msg: str = Field(description="面向 Agent 的中文说明")  # 给模型和前端看的说明
    updated_segments: list[TrainSegment] = Field(default_factory=list)
    accepted: list[TrainSubmitSelection] = Field(  # 通过的内容
        default_factory=list, description="校验通过的选中项（原样回显）"  # 默认空列表
    )  # Field 写完了
    # 每段选中的文字（"A→B G547 08:00-12:00 二等座553元"）：
    # 提交成功后接口用它拼一句"用户消息"，接着跑住宿步，所以要带出去
    texts: list[str] = Field(
        default_factory=list, description="已选定各段的展示文本，按行程段顺序排列"  # 默认空列表
    )  # Field 写完了


class TrainRequeryRequest(BaseModel):
    segment_id: str
    candidate_version: int = Field(ge=1)
    criteria: TrainSearchCriteria


class TrainRequeryResult(BaseModel):
    ok: bool
    code: Literal["OK", "STALE_CANDIDATE", "SEGMENT_NOT_FOUND", "INVALID_CRITERIA",
                  "INVALID_STATION", "QUERY_FAILED", "NO_MATCH", "NO_AVAILABLE_TICKET", "STEP_MISMATCH"]
    msg: str
    segment: TrainSegment | None = None
