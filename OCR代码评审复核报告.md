# 途灵 RouteMind 后端 · OCR 代码评审复核报告

> **复核对象**：`RouteMind-scan.html`（Open Code Review 会话详情，108 条评审意见）
> **被评审代码**：`E:\workplace\py-houduan\RouteMind\backend`（FastAPI 0.124.4 / Pydantic 2.12.5 / SQLAlchemy 2.0.45 / asyncpg 0.32.0 / bcrypt 5.0.0 / Python ≥3.13）
> **复核方式**：逐条回到源码核对，关键结论追到依赖库源码（`asyncpg/pgproto/codecs/uuid.pyx`、`sqlalchemy/sql/sqltypes.py`、`fastapi/routing.py`）；未跑数据库集成测试
> **结论一句话**：108 条里真正**必须马上修**的只有 2 组（5 条意见）；约 33 条值得本轮修；其余是清理项，另有 **2 条误报**（含唯一的 critical）。

---

## 0. 一页结论

### 0.1 OCR 的分级 vs 复核后的分级

| 分级 | OCR 原始 | 复核后 | 说明 |
|---|---:|---:|---|
| 必修（P0，上线阻断） | 1（critical） | **5** | 唯一那条 critical 是误报；真正的必修项 OCR 只标了 high |
| 建议本轮修（P1） | 13（high） | **33** | 多数 high 成立，但按"影响面 × 触发概率"重新排了序 |
| 顺手改（P2） | 56（medium） | **67** | 大部分是边界、日志、类型、注释，可批量过一遍 |
| 记录不改（P3） | 38（low） | **1** | 潜在风险，当前无调用路径 |
| 误报 | — | **2** | 见第 5 节，附源码证据 |

### 0.2 五个关键判断

1. **唯一的 critical 是误报。** OCR 说"asyncpg 的 UUID 编解码器只接受 `uuid.UUID` 实例，传字符串必抛错，因此所有依赖 `get_current_user` 的接口都会 500"。实测源码：`asyncpg/pgproto/codecs/uuid.pyx:15-18` 明确接受 `str`（`PyUnicode_Check` 分支），项目锁的是 asyncpg 0.32.0。**登录态接口不会挂**。真实的小问题是"`sub` 不是合法 UUID 时会 500 而不是 401"，属于加固项，不是阻断项。
2. **真正该先修的是 OCR 标成 high 的两条**：写死的默认 JWT 密钥（`config.py:25`，生产环境照常启动）+ bcrypt 72 字节上限缺失（`schemas/user.py:14`，注册接口可被一个长密码打成 500）。
3. **OCR 有一条说对了机制、但说重了影响**：`get_db()` 里的 `commit()` 确实在响应发出之后执行（已在 fastapi 0.124.4 的 `routing.py:102-107` 核实），但**现有所有写路径都在服务层显式 commit 了**，所以这是"给后来人埋的坑"，不是当前线上 bug。
4. **两条会真实伤到用户的逻辑 bug 被 OCR 标成了 medium/high，值得提前处理**：① 交通汇总以 `from→to` 作键，行程里出现重复方向段时永远提交不上（`transport.py:79`）；② 1 天行程凭空多出 1 晚房费（`hotel_flow.py:85` 与 `trip_schedule.booked_nights:103` 双重 `max(days-1, 1)`）。
5. **108 条里有约 12 组重复**（`from_orm` 2 条、`class Config` 2 条、bcrypt 3 条、CORS 3 条、时区 2 条、软删除 2 条……），实际独立问题约 92 个。读报告时要按"根因"合并，不要按条数排优先级。

---

## 1. 复核方法

1. 从 HTML 中提取 108 条意见（文件、行号、问题描述、建议改法）。
2. 按"触发路径是否可达 → 失败后果 → 是否已被别处兜住"三问逐条回到源码核对。
3. 涉及第三方库行为的结论，直接读 `.venv` 里的依赖源码，不凭记忆下判断。
4. 判定口径：
   - **必修**：安全或可用性被破坏，或未登录/普通用户一次请求即可触发 500。
   - **建议**：真实缺陷，触发条件需要正常业务路径或并发/异常路径，值得本轮修。
   - **顺手改**：不影响正确性，但会在排障、重构、后续扩展时咬人。
   - **记录不改**：潜在风险，当前没有调用路径，先记录。
   - **误报**：结论与代码/依赖实际行为不符。

---

## 2. 必修（P0）：上线前必须处理

### P0-1 生产环境会用公开的默认 JWT 密钥签发令牌

- **位置**：`backend/app/config.py:24-27`、`backend/app/main.py:39-44`（OCR #40、#71）
- **OCR 说法**：默认密钥写死；`main.py` 只打日志不阻断；建议 field 必填或 production 下 `model_validator` 抛错。
- **复核**：**成立，且是本次报告的第一优先级。**
  - 默认值 `travel-jwt-secret-change-in-prod` 恰好 32 字符，`len(...) < 32` 的长度检查抓不到它；
  - 真正命中检查的分支只调用 `app_logger.error(...)`，服务照常启动；
  - 同一把密钥还被 `app/services/static_map.py` 用来派生地图封面签名，泄漏面不止登录。
- **为什么必须改**：密钥公开 = 任何人都能构造任意 `sub` 的 token（`create_access_token` 只验签名）。配合 `dependencies.py` 里"查库确认用户存在"还能挡一部分，但只要知道任一用户 UUID（列表接口、分享链接都可能暴露）就能完整冒用。
- **怎么改**（配置层收口，启动层保留提示）：

```python
# app/config.py
from pydantic import AliasChoices, Field, model_validator

_PLACEHOLDER_SECRET = "travel-jwt-secret-change-in-prod"


class Settings(BaseSettings):
    ...
    @model_validator(mode="after")
    def _check_jwt_secret(self) -> "Settings":
        if self.app_env.lower() in {"prod", "production"}:
            if self.jwt_secret_key == _PLACEHOLDER_SECRET or len(self.jwt_secret_key) < 32:
                raise ValueError(
                    "生产环境必须配置 32 位以上的 JWT_SECRET_KEY，"
                    "生成方式：python -c \"import secrets; print(secrets.token_urlsafe(48))\""
                )
        return self
```

- `main.py:39-44` 的检查可以保留，但改成"开发环境提示 + 生产环境不可能走到这里（validator 已拦）"，避免两处规则各写一半。
- **验证**：`APP_ENV=production JWT_SECRET_KEY=travel-jwt-secret-change-in-prod uv run python -c "from app.config import settings"` 必须报 `ValidationError`。
- **顺手补一条测试**：用默认密钥签一个伪造 token 打 `/api/v1/users/me`，断言 401。

---

### P0-2 密码超过 72 字节，注册/登录直接 500

- **位置**：`backend/app/schemas/user.py:14`（注册）、`schemas/user.py:20`（登录）、`backend/app/api/v1/users.py:43`、`users.py:70`（OCR #14、#96、#97）
- **OCR 说法**：`bcrypt~=5.0.0` 对 >72 字节密码抛 `ValueError`；schema 只有 `min_length=6`，没有上限；注册和登录都会 500。
- **复核**：**成立。** bcrypt 4.x 对超长密码只是告警后截断，**5.0.0 改为直接抛 `ValueError`**（`uv.lock:270-271` 锁的正是 5.0.0）。这是**未登录用户一个请求就能触发的 500**，也是唯一一个"低门槛、确定性触发"的可用性问题。
- **为什么必须改**：`POST /users/register` 是开放接口；任何脚本用 100 字节密码即可稳定打出 500 与堆栈日志，既是可用性问题也是日志噪声/资源消耗点。注意 bcrypt 的上限按 **UTF-8 字节**算，24 个汉字就是 72 字节。
- **怎么改**（校验放在 schema，两处共用一条规则）：

```python
# app/schemas/user.py
from pydantic import BaseModel, EmailStr, Field, field_validator

_BCRYPT_MAX_BYTES = 72


def _check_bcrypt_length(value: str) -> str:
    if len(value.encode("utf-8")) > _BCRYPT_MAX_BYTES:
        raise ValueError("密码过长（UTF-8 编码后最多 72 字节，约 24 个汉字）")
    return value


class UserRegister(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)
    email: EmailStr
    password: str = Field(..., min_length=6)

    _pw_len = field_validator("password")(_check_bcrypt_length)


class UserLogin(BaseModel):
    username: str
    password: str

    _pw_len = field_validator("password")(_check_bcrypt_length)
```

- 这样超长密码得到 **422 + 中文提示**，而不是 500。
- **可选加固**：`app/utils/security.py` 的 `hash_password/verify_password` 里再兜一层（`password.encode()[:72]` 或显式 `ValueError`），防止将来别处绕过 schema 直接调用。
- **验证**：`curl -X POST /api/v1/users/register -d '{"username":"a","email":"a@b.com","password":"'$(python -c "print('x'*100)")'"}'` 应返回 422；`/users/login` 同密码对已存在用户应返回 401 而不是 500。

---

## 3. 建议本轮修（P1）：真实缺陷，按影响面排序

> 每条给出：位置 → 为什么会发生 → 怎么改。OCR 原编号写在括号里，便于回查。

### G1 会话接口的入参没有收口，三个 500（#6 #7 #8 #89 #90 #91 #107）

**位置**：`api/v1/conversations.py:25`、`:46-50`、`:72-76`、`:106-110`、`:89-90`；`schemas/conversation.py:12,17,18`；`services/conversation_service.py:32-42`

| 现象 | 原因 | 改法 |
|---|---|---|
| `POST /conversations` 传 `{"title": null}` → 500 | `ConversationCreate.title` 是 `Optional[str] = "新对话"`，显式 `null` 会覆盖服务层默认值，写进 `NOT NULL` 列 | 路由里 `data.title or "新对话"`，或把字段改成 `str = "新对话"` |
| `GET /conversations/abc` → 500 而非 404 | 路径参数是裸 `str`，直接进 `Conversation.id == conversation_id`；asyncpg 解析失败抛 `ValueError`，不被 `HTTPException` 处理 | 复用现成的 `conversation_service.get_owned_conversation()`（它已经做了 `uuid.UUID()` + 捕获 `ValueError`）；`GET/PATCH/DELETE` 三处都用 |
| `PATCH` 可把 `status` 写成任意值（`"archive"`、`"deleted"`） | `ConversationUpdate.status: Optional[str]` 无约束，直接落库 | `status: Literal["active", "archived", "deleted"] | None = None` |
| `PATCH` 传 201 字标题 → 500 | 列是 `String(200)`，schema 无 `max_length` | `title: Optional[str] = Field(None, max_length=200)` |
| 已软删的会话仍能读、能继续聊 | `get_owned_conversation()` 与三个路由的查询都没过滤 `status != "deleted"`，只有 `list_conversations` 过滤了 | 在 `get_owned_conversation` 的 `where` 里加 `Conversation.status != "deleted"`，一处修完全部调用方（`messages.py`、`skills.py`、`chat_contract_service.py` 都走它） |

**统一改法示意**：

```python
# services/conversation_service.py:38
result = await db.execute(
    select(Conversation).where(
        Conversation.id == conv_id,
        Conversation.user_id == user_id,
        Conversation.status != "deleted",   # 软删的当不存在
    )
)
```

```python
# api/v1/conversations.py:25
conversation = await conversation_service.create_conversation(db, user.id, data.title or "新对话")
```

**为什么值得优先**：这是用户可直接触发的 4 个 500/越权语义问题，改动量不到 20 行，是全篇性价比最高的一组。

---

### G2 注册并发撞唯一约束 → 500（#13）

- **位置**：`api/v1/users.py:24-48`
- **原因**：`username`/`email` 是 `unique=True`，但代码是 check-then-act：两个请求同时通过 `SELECT`，第二个 `commit()` 抛 `IntegrityError`，没有转换 → 500。
- **改法**：

```python
from sqlalchemy.exc import IntegrityError

try:
    await db.commit()
except IntegrityError:
    await db.rollback()
    raise HTTPException(status_code=409, detail="用户名或邮箱已被占用")
```

- 顺带可以删掉那两次 `SELECT` 预检查（或保留做友好提示），**让数据库约束成为唯一真相**。
- **验证**：并发 20 个同名注册请求，期望 1 个 200 + 19 个 409，日志里无 500。

---

### G3 交通汇总以 `from→to` 作键：重复方向段永远提交不上（#24 #26 #27）

- **位置**：`capabilities/base/transport.py:79-84`；受影响调用方 `driving_flow.py:135`、`:168`，以及高铁/航班同构的 `train_flow.py` / `flight_flow.py`
- **原因**：`Ledger.selections` 的键是 `f"{leg.from_}→{leg.to}"`。行程里一旦出现重复方向（如 北京→上海→北京→上海），字典会把两段合并成一条，`len(ledger.selections) != len(legs)` 恒成立 → 用户**每一段都选了**，卡片仍报 `INCOMPLETE` / `STEP_MISMATCH`，且无法通过重试绕过。
- **为什么这条比 OCR 标的 medium 更值得修**：它是**不可恢复**的死锁式失败，用户只能放弃重排行程；而重复往返在"目的地选多个城市"的表单里是合法输入。
- **改法**（推荐：键里带段序号，保持 keys 的人类可读性）：

```python
# transport.py:79
selections.setdefault(key, text)
```
不够，必须让键唯一。两种方案：

```python
# 方案 A（推荐）：键带序号，Ledger 语义不变
for index, (leg, entry) in enumerate(zip(legs, entries), 1):
    key = f"{index}:{leg.from_}→{leg.to}"
```
代价：`texts`、预算、前端展示里的键都会变，需要同步（`commit_legs`、`trip_schedule`、预算汇总都按这个 key 取值）。

```python
# 方案 B（改动最小）：判完整改用 texts 的条数，键可以继续合并
if len(ledger.texts) != len(legs):
    ...
```
代价：`selections` 仍会丢一段的选择，预算价会被后一段覆盖（`prices[key]` 同键）。

**结论**：如果 `selections` 只用于"是否完整 + 展示文字"，先上方案 B 立刻止血；如果预算/行程引用它，按方案 A 做，并把 `driving_flow.py:135/168` 一并改成 `len(ledger.texts)`。

- **验证用例**：构造 `北京 → 上海、北京、上海` 的 4 段行程，提交后应能推进到住宿步。

---

### G4 1 天行程凭空多住一晚（#33）

- **位置**：`capabilities/hotel_multi_segment/hotel_flow.py:85`；同源 `core/trip_schedule.py:103`、`:148`
- **原因**：两处都用 `max(days - 1, 1)` 兜底。`travel_days == 1` 时 `last_out = 1`，`cin=0, cout=1` → 弹出酒店卡片；预算侧同样按 1 晚计费。
- **为什么不是简单改成 `days - 1`**：只改 `hotel_flow` 会让"酒店卡片（0 晚）"和"预算（1 晚）"打架。**必须两处同改**，并且明确产品口径：1 天往返到底订不订房。
- **改法**：

```python
# hotel_flow.py:85 与 trip_schedule.py:103/148 统一
last_out = max(days - 1, 0)   # 1 天行程 = 0 晚
```
预算侧 `booked_nights` 同步改成 `max(days - 1, 0)`；`_stay_windows` 在 0 晚时自然不产出酒店段，卡片数量与预算就一致了。
- **验证**：`travel_days=1` 走一遍规划，断言 `payload.segments == []` 且住宿预算为 0。

---

### G5 酒店分段会静默消失（#34）

- **位置**：`capabilities/hotel_multi_segment/hotel_flow.py:234-253`
- **原因**：
  - 受影响城市 `affected` 但新查询没返回（上游失败）→ `fresh is None` → `merged` 里没有这个城市；
  - 未受影响城市又不在 `previous` 里（`query_segments` 排除了它）→ 同样不 append。
  - 结果：城市从卡片里**无声消失**；`auto_select_hotels` 用 `len(texts) != len(payload.segments)` 比对，段数也一起少了，于是"完整"校验通过，行程在缺这座城住宿的情况下继续生成。
- **改法**：循环末尾兜底，保证 `len(merged) == len(segments)`：

```python
for index, item in enumerate(segments, 1):
    ...
    if not appended:
        # 查不到也要占位：把旧的挂回去，或给一个"查询失败"的空段
        merged.append(old or HotelSegment(
            segment_id=f"h{index}", city=item.city,
            hotel_list=[], brand_list=[], query_failed=True))
```
- 前端需要认识"空段/失败段"（现有灰卡机制可直接复用）。
- **验证**：mock 上游让某城查询失败，断言卡片城市数 = 行程城市数，且自动模式不会推进。

---

### G6 天气查询把"查不到这一天"静默变成"给你四天"（#66 #67）

- **位置**：`mcp_core/servers/weather_server.py:93-95`、`:30`
- **原因**：`casts = matched if matched else casts`。过去日期、超 4 天范围、格式写错，全部退化成"返回全部预报"；调用方无法区分。外层再把 `res.json()` 的失败包成 `str(e)`，用户看到的是"数据源查询失败"。
- **为什么值得修**：天气直接进提示词与用户话术，"给了错误那天的天气"是事实性错误，比 500 更伤。
- **改法**：

```python
if date:
    matched = [c for c in casts if c.get("date") == date]
    if not matched:
        return json.dumps({
            "error": f"没有 {date} 的预报",
            "available_dates": [c.get("date") for c in casts],
        }, ensure_ascii=False)
    casts = matched
```
- 同时补状态码检查：

```python
if response.status_code != 200:
    return json.dumps({"error": f"高德返回 HTTP {response.status_code}"}, ensure_ascii=False)
```
- 日期格式在入口处用 `date.fromisoformat` 校验一次，非法直接返回错误。

---

### G7 压缩失败 → 助手回复不落库（#100）

- **位置**：`services/chat_compress_service.py:18`；触发点在 `services/chat_contract_service.py:297-316`
- **原因**：`compress_content` 在 297 行的 `try` 内、`db.add(Message(...))` 之前。压缩是一次 LLM 调用（会超时/限流），失败后直接跳到 `except`（313），跳过落库并推 `ROLE_ERROR`——而正文**早就流式发给用户了**。用户看得到回复，刷新就没了。
- **改法**：

```python
# chat_compress_service.py
async def compress_content(text: str) -> str:
    try:
        ...
        return out.strip() or text
    except Exception:
        app_logger.exception("压缩失败，落全文")
        return text          # 降级，绝不把异常抛给主流程
```
- 把"压缩"重新定位成**纯优化**，失败必须是 no-op。
- **验证**：mock LLM 抛超时，断言 `Message` 仍写入且 `content == full_text`。

---

### G8 长期记忆读失败被当成"新用户"，下一次写入覆盖真实画像（#57）

- **位置**：`core/store.py:126-141`（`get_user_profile`）、`:185-...`（`get_travel_history`）
- **原因**：`except Exception: return UserProfile()`。读失败（DB 抖动、`ValidationError`）与"从没存过"不可区分；而所有 `update_*` 都是"读 → 改 → 写"。
- **后果**：一次瞬时读失败 + 一次偏好更新 = 用户历史画像被空对象覆盖，**不可恢复**。这是本次评审里数据风险最高的一条（比多数 medium 严重）。
- **改法**：

```python
except Exception:
    app_logger.exception("读取用户画像失败")   # 保留 traceback
    raise                                    # 让"更新偏好"这类写路径失败，而不是拿空档案去覆盖
```
读取接口（如聊天前加载记忆）可以捕获后降级为空档案，但**写路径必须把异常抛出去**——区分"读"和"读-改-写"两种调用语境。

---

### G9 卡片缓存不再镜像前端（#29）

- **位置**：`capabilities/driving_multi_segment/driving_agent_tool.py:120-121`
- **原因**：非法输入 / 空段两条早返回路径把 payload 推给前端，却没写 `_PAYLOAD_CACHE`（文档承诺"缓存 = 用户最后看到的候选"）。下一次提交会拿**上一轮行程**的候选做校验；更糟的是自驾卡片 `segment_id` 是位置化的 `s1…sn`，旧候选的 id 恰好和新行程对得上，旧路线会被静默记进新行程。
- **改法**：两条早返回在 `return payload` 前 `_PAYLOAD_CACHE.store(payload, cache_key)`（或显式 `discard`，取决于产品语义），保证缓存永远 = 最后一次展示。
- **验证**：发起一次空段自驾 → 修改行程 → 再提交，断言不会把旧路线写进 `selected_transport_legs`。

### G10 单段异常拖垮整张自驾卡片（#30）

- **位置**：`driving_agent_tool.py:129-132`
- **原因**：`_query_one_leg` 的 `try` 只裹了 `ainvoke`，解析/`float()`/`DrivingSegment` 构造失败会逃出来；`gather` 默认 `return_exceptions=False` → 整批抛错，什么也不返回、也不缓存，与文档"出任何错都返回空段"相反。
- **改法**：`gather(..., return_exceptions=True)`，把异常映射成灰段：

```python
results = await asyncio.gather(*(_query_one_leg(leg) for leg in legs), return_exceptions=True)
segments = [seg if not isinstance(seg, Exception) else _failed_segment(leg)
            for leg, seg in zip(legs, results)]
```
（`flight_agent_tool` 已经是这个写法，直接对齐。）

### G11 住宿区间写反 → 静默空列表（#38）

- **位置**：`capabilities/hotel_multi_segment/hotel_skill_schema.py:71-74`
- **原因**：只校验了单值范围（`ge=0`），没校验 `priceMin <= priceMax` / `starMin <= starMax`。`_filter_and_sort` 两个条件同时硬过滤，区间写反 → 全筛掉 → `mode="hotel"` 的空列表，无任何报错。`build_args` 里对星级做了对调，这里没做，行为不一致。
- **实际触发**：LLM 解析"500 以上、300 以下"这类前后矛盾的话，或者用户手动改表单。
- **改法**：模型层归一化 + 报错：

```python
@model_validator(mode="after")
def _normalize_ranges(self):
    if self.priceMin is not None and self.priceMax is not None and self.priceMin > self.priceMax:
        self.priceMin, self.priceMax = self.priceMax, self.priceMin
    if self.starMin is not None and self.starMax is not None and self.starMin > self.starMax:
        self.starMin, self.starMax = self.starMax, self.starMin
    return self
```

### G12 数据库连接串没有转义（#41）

- **位置**：`config.py:94-99`
- **原因**：`f"postgresql://{user}:{password}@..."`。密码含 `@ : / ? # %` 任一字符，DSN 解析错位（`p@ss` 会把 host 变成 `ss@localhost`）。排查成本极高（表现为"连不上/连错库"）。
- **改法**：

```python
from urllib.parse import quote_plus

@property
def database_url(self) -> str:
    user = quote_plus(self.postgres_user)
    pwd = quote_plus(self.postgres_password)
    return f"postgresql://{user}:{pwd}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
```
- 加一条单测：密码含 `@`/`/` 时 `make_url(...)` 能正确解析出 host/port。

### G13 连接池没有 `pool_pre_ping`（#83）

- **位置**：`models/base.py:30-35`
- **原因**：长时间空闲或 DB 重启后，池里的死连接会被取出，首个请求直接 `ConnectionDoesNotExistError`。对"白天没人用、晚上有人用"的校园项目尤其容易碰到。
- **改法**：`pool_pre_ping=True, pool_recycle=1800`，两行配置换掉一整类"偶发 500"。

### G14 启动器在非 Windows 上会崩（#86）

- **位置**：`app/run.py:12-20`、`:36`
- **原因**：`sys.platform == "win32"` 之外不建 loop，第 36 行 `asyncio.get_event_loop()` 依赖已废弃的隐式创建；Python 3.14+ 直接 `RuntimeError`。项目 `requires-python >=3.13`，而部署多在 Linux。
- **改法**：

```python
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
```
- 顺带解决 #87（loop 在 import 时就创建）和 #88（永不关闭）。

### G15 生命周期与静态目录的小坑（#72 #73）

- **`main.py:57-61`**：`await mcp.close()` 写在 `yield` 之后、没有 `try/finally`。应用运行期抛异常时，`asynccontextmanager` 会把异常抛回 `yield` 处，`mcp.close()` 被跳过 → MCP 子进程/会话泄漏，进程可能挂住不退出。

```python
yield
# 改成 try/finally
```
- **`main.py:108`**：`image_folder = os.path.join(os.getcwd(), "image")` 依赖启动目录。用 `uvicorn app.main:app` 从仓库根目录起，上传的图在 `/image/...` 下 404，还会悄悄新建一个空目录。改用 `app.config.BASE_DIR`。

### G16 上游失败被记成成功（#103）

- **位置**：`services/amap_client.py:79-82`
- **原因**：`ok = data is None or status == "1"`，而 `_parse` 对**任何非 JSON 正文**（含 502 的 HTML 错误页）都返回 `(None, "")` → `AMAP_REQUESTS{result="ok"}` 递增。高德全挂时监控面板显示一切正常。
- **改法**：`ok = resp.is_success and (data is None or str(data.get("status")) == "1")`。
- **验证**：mock 一个 502 文本响应，断言 `rejected` 计数 +1。

### G17 注册邮箱长度与列宽不一致（#98）

- **位置**：`schemas/user.py:13` vs `models/user.py:26`
- **原因**：`EmailStr` 允许 ~254 字符，列是 `String(100)`。长邮箱过校验、挂 INSERT（500）。
- **改法**：`email: EmailStr = Field(..., max_length=100)`（或把列改到 `String(254)`，但要做迁移）。

### G18 其他两条"顺手就能修"的 P1（#2 #49）

- **`dependencies.py:12`**：`HTTPBearer()` 默认 `auto_error=True`，缺 `Authorization` 头时抛 **403**，与本文件其他分支的 401 不一致，前端只在 401 时跳登录。

```python
security = HTTPBearer(auto_error=False)

async def get_current_user(credentials=Depends(security), db=Depends(get_db)):
    if credentials is None:
        raise HTTPException(401, "未登录", headers={"WWW-Authenticate": "Bearer"})
```
- **`train_skill_schema.py:37-39`**：`TrainLeg.travel_date` 非可选，而 `build_train_multi_segment_payload` 用 `TrainLeg.model_validate(leg)` 校验 LLM 产出的 JSON；模型偶尔给 `"date": null`，整个 `try` 被吞，返回空 `segments=[]`——**整张高铁卡片一段都不剩**。加 `BeforeValidator` 把 `None` 变成 `""`，或在校验前 `leg.setdefault("date", "")`。

---

## 4. 顺手改（P2）：可以一个 PR 批量过

按主题分组，逐条对应附录编号。

### 4.1 Pydantic v1 遗留（#9 #12 #92 #93 #99）
- `BaseModel.from_orm(obj)` → `Model.model_validate(obj)`：`conversations.py:26/36/60/95`、`users.py:56/81/90`。
- `class Config: from_attributes = True` → `model_config = ConfigDict(from_attributes=True)`：`schemas/user.py:31`、`schemas/conversation.py:31`。
- 现状：pydantic 2.12.5 仍支持，只发 `PydanticDeprecatedSince20` 警告；但 v3 会移除，趁现在只有 2 个文件。

### 4.2 日志（#5 #19 #54）
- 3 处 `app_logger.info(f"...")` 改成惰性 `"%s", arg`：`chat_router.py:61`、`payload_cache.py:83`（及其 `get`/`store` 各一处）。
- `response.py:33` 的全局异常日志补上 `request.method` 与 `request.url.path`——线上只看 traceback 不知道是哪个接口。

### 4.3 过宽的 `except Exception`（#22 #65 #104 #105）
- `common.py:26` → `except (TypeError, ValueError)`（只包住可预期的解析失败）；
- `search_server.py:75` → 缩到 HTTP 调用 + 解析段；
- `amap_client.py:75` → `except httpx.HTTPError`；
- `amap_client.py:64` → `data = resp.json(); if not isinstance(data, dict): return None, ""`。
- 原则：**兜底要留给最外层（`global_http_middleware`）**，中间层只捕获它真的能处理的异常。

### 4.4 边界与空值（#17 #23 #62 #63 #64 #42 #43 #44 #45 #60 #61 #101）
| 项 | 位置 | 改法 |
|---|---|---|
| 未知发车时间排到卡片最前 | `selection.py:74` | 排序键用 `dep_of(x) or "99:99"`，未知放最后 |
| 空日期继续下传 | `common.py:44-45` | `_leg_query_date()` 返回 `""` 时记日志并跳过该段，别拿空 `date` 去打 MCP |
| `content: null` 切片崩 | `search_server.py:66` | `(r.get("content") or "")[:300]` |
| `results: null` | `search_server.py:68` | `(data.get("results") or [])` |
| `max_results<=0` | `search_server.py:37` | `max_results = min(max(max_results, 1), 10)` |
| `_as_text(None)` → `"None"` | `hotel_parser.py:133` | `return "" if value is None else str(value).strip()` |
| `nights<=0` 除零 | `hotel_parser.py:164` | 调用侧传 `max(1, nights)`，或函数内 `nights = max(1, nights)` |
| `price_min` 读进来没用 | `hotel_parser.py:280` | 要么下推为 `minPricePerNight`，要么在 docstring 明确"只做本地过滤" |
| 流对象无 closed 状态 | `event_stream.py:36-37` | 加 `self._closed`，`__anext__` 开头检查；`close()` 幂等 |
| `if avg_budget:` 忽略 0 | `store.py:256` | `if avg_budget is not None:` |
| `preferred_types: List[str] = None` | `store.py:245` | `Optional[List[str]] = None` |
| 改调用方对象 | `store.py:145` | `saved = profile.model_copy(update={"updated_at": ...})` 再存 |
| `AIMessage.content` 可能是 list | `chat_compress_service.py:19` | `text = msg.content if isinstance(msg.content, str) else str(msg.content)`，空则返回原文 |

### 4.5 类型与契约（#4 #46 #50 #25 #21 #76 #78 #39）
- `chat_router.py:44` 返回类型 `dict | BaseModel` → `RouterResult`（现在是 `router` 完就直接属性访问，注解反而误导）。
- `events.py:30` `role: str` → `Literal["main","plan","memory",...]`（跨前后端契约，写错一个字母前端就渲染不出来）。
- `train_skill_schema.py:150` `code: str` → `Literal["OK","INCOMPLETE","STEP_MISMATCH","STALE_CANDIDATE"]`。
- `transport.py:130` `agent_config: tuple = ()` → `Optional[tuple[Any, Any]] = None`（现在传 `get_agent_and_state` 的三元组会 "too many values to unpack"）。
- `payload_cache.py:27` `name` 字段从未使用 → 要么在 `store/discard` 日志里用上，要么删掉。
- `user.py:30` `preferences: Mapped[dict]` 与 `nullable=True` 自相矛盾 → 改 `Mapped[dict | None]` 并处理 `None`。
- `user.py:43` `"Conversation"` 前向引用没导入 → 加 `if TYPE_CHECKING: from app.models.conversation import Conversation`（消除 F821，IDE 能跳转）。
- `hotel_skill_schema.py` 的 `populate_by_name=True` 在没有 alias 的模型上是空操作，配合 `extra="ignore"` 会把 snake_case 入参**静默丢弃** → 给需要兼容的字段补 `validation_alias=AliasChoices(...)`，或改 `extra="forbid"` 让问题暴露。

### 4.6 注释/文档与实现不一致（#32 #28 #79 #80 #16 #18 #10）
- `train_multi_segment/__init__.py:8`：注释说"校验 segment_id"，实际校验 `option_id`。
- `driving_flow.py:106`：`_any_ok` 的实现是 `all(...)`，名字语义相反；`_payload_for` 文档"每段都失败就不缓存"也与实现（每段都成功才缓存）不符。
- `cities.py:6`：模块 docstring 与数据条数/结构不符；`:28` `吉林市` 是全表唯一带"市"后缀的（343 个里就它一个），前端下拉会不一致。
- `selection.py:53`：docstring 写 `06:00~22:00`，实现是 `_EARLIEST <= t < _LATEST`（22:00 整不算）。半开区间是惯例，**建议改注释**而不是改代码——改代码会让"22:00 之后出发算不合理"这条产品规则在 22:00 整失效。
- `selection.py:14`：指向的 `tests/test_transport_selection.py` **不存在**（`backend/tests/` 下只有 `test_city_stays`、`test_hotel_*`、`test_replan_service` 等十余个用例，没有一个 import 本模块的函数）。要么补测试，要么删掉这句指引；抽取行为契约（22:00 边界、`_NEAR_BEST/_NEAR_MAX` 的随机挑选）本来就需要它。

### 4.7 数据库/模型细节（#68 #69 #75 #77 #84 #55 #56 #94 #95 #102 #52 #53）
- `itinerary_plan.py:20`：`plan_id` 是主键，`index=True` 多建一个完全冗余的索引（`init.sql` 里也有）。**要和 `backend/init.sql` 一起改**，否则 model 与建表脚本继续漂移。
- `itinerary_plan.py:25-26`：`conversation_id` 只有普通索引，"一个会话一份清单"靠应用层读-改-写维持，并发会插出两行。加 `unique=True`（需要先清理存量重复，见迁移脚本）。
- `message.py:36`、`user.py:32`：`DateTime` 无 `timezone=True`，而 `Conversation.created_at` 是带时区的 → 同一份响应里两种时间语义，前端 `new Date()` 会显示偏小时。统一 `DateTime(timezone=True)` + 同步 `init.sql` 的 `TIMESTAMP WITH TIME ZONE`。
- `conversation.py:33`：`extra_info` 用裸 `JSON`，就地 `conv.extra_info["k"]=v` 不会被标脏 → 用 `MutableDict.as_mutable(JSON)`。
- `store.py:66-75`：初始化失败时 pool 没关（重试会再建一个，泄漏连接）；`close()` 里 `if self.store: pass` 是空块，且不重置 `store/pool`（二次 lifespan 会拿到已关闭的池）。
- `migrate_static_map_urls.py:26`：`select(ItineraryPlan)` 全表进内存（含每行 `plan_data` 大 JSON）；`:34-35` 最后一次性 commit（长事务 + 失败回滚全部）。用 `yield_per`/分批 + 每 N 行 commit。
- `city_service.py:13`：`_CITIES` 是模块级 list，`list_cities` 直接返引用；谁 `sort()/append()` 一下就污染全进程。返回 `[dict(c) for c in _CITIES]` 或存元组。
- `response.py:60/73`：`headers = {k: v for k, v in resp.headers.items() ...}` 会把重复头（多个 `Set-Cookie`）折叠成一条。改 `resp.raw_headers` 过滤 `content-length`。**当前项目不用 Cookie，暂时无影响**，属于提前埋雷。
- `response.py:37`：500 兜底响应没经过 `CORSMiddleware`（CORS 注册在最里层），浏览器看到的是 CORS 报错而不是 500 报文。两条修法：CORS 最后注册（最外层），或在兜底响应里补 `Access-Control-Allow-Origin`。
- `response.py:38`：`str(err)` 直接回给前端。注释说"不暴露路径"，但 `FileNotFoundError`/驱动异常的 message 里就带绝对路径和主机名。改固定文案 `"服务器内部错误"`，详情只进日志。

### 4.8 小规模一致性（#35 #37 #58 #59 #48 #47 #31 #42 #103 #104）
- `hotel_flow.py:393`：提交前的 `current_step` 是 check-then-act，无锁；双击/并发提交可双双推进状态机。加每会话 `asyncio.Lock` 或 CAS。
- `hotel_flow.py:69`：`travel_days` 及各数值条件用裸 `int()/float()`，非数字直接 `ValueError` 打断整个住宿步。用 `_safe_int(v, default)`。
- `hotel_flow.py:207`：用 `item.startswith(segment.city)` + 名称子串匹配恢复预选，"如家"会选中"如家精选"。改成用结构化字段（酒店 id/品牌 id）比对。
- `store.py:159-161`：`update_*` 全是读-改-写无锁；LangGraph 同一轮并发调用多个工具时会互相覆盖。加每用户锁或改成单次原子更新。
- `store.py:234-236`：`visited_attractions` 用 `set` 去重 → 顺序随机，`format_memory_for_prompt:310` 取 `[-10:]` 标"最近 10 个"其实是随机 10 个（正是上面 destination 代码用 `dict.fromkeys` 修过的问题）。改用 `list(dict.fromkeys(...))`。
- `memory_models.py:48/64`：`start_date/end_date` 只声明 `YYYY-MM-DD` 不校验；`avg_budget_per_night` 可为负。加 `field_validator` 与 `ge=0`。
- `driving_skill_schema.py:61-63`：`tolls/traffic_lights` 恒为 0，"未知"和"确实免费"混为一谈，等于替用户断言不收费。前端未引用这两个字段，改 `None` 成本很低。
- `amap_client.py:100-101`：`_send` 已经解析过正文，`get_json` 又 `_parse` 一遍，纯重复解码（每次高德请求两次 JSON 解析）。让 `_send` 把 `data/info` 一起返回。

---

## 5. 误报、降级与"不建议改"

> 这一节是本次复核最重要的部分：**评审意见不能照单全收**。

### 5.1 误报 1：唯一的 critical —— "asyncpg 不接受 UUID 字符串，所有登录接口 500"（#1）

- **OCR**：`sub` 是 `str(user.id)`，`User.id` 是 `UUID(as_uuid=True)`，asyncpg 只接受 `uuid.UUID` 实例，传字符串直接抛错 → 所有依赖 `get_current_user` 的接口 500。
- **实际**：
  - `backend/.venv/Lib/site-packages/asyncpg/pgproto/codecs/uuid.pyx:8-20`：`uuid_encode` 的第一个分支接受 `pg_UUID`，**第二个分支 `elif cpython.PyUnicode_Check(obj)` 明确接受 str**（`pg_uuid_bytes_from_str` 解析）。项目锁 asyncpg 0.32.0（`uv.lock:186-187`），此行为已存在多年。
  - `sqlalchemy/sql/sqltypes.py:3727-3752`：`Uuid.bind_processor` 在方言支持原生 UUID 时返回 `None`，所以 str 原样交给 asyncpg —— 而 asyncpg 接受它。
  - 因此 `User.id == "550e8400-..."` 是能正常工作的。
- **留下的真实小问题**：`sub` 不是合法 UUID（长度不在 32–36、含非法字符）时，asyncpg 抛 `ValueError`，SQLAlchemy 不会翻译成 DBAPI 错误，最终 500 而不是 401。**伪造 token 需要密钥**——而默认密钥恰好是公开的（见 P0-1），两者叠加才构成实际攻击面。
- **建议**：不按 critical 处理；把 UUID 规范化当作**防 500 的加固**顺手做（8 行，见附录 #1 的改法），并把 P0-1 修掉，攻击面自然消失。
- **教训**：LLM 评审对"第三方库行为"的判断必须回源码核对。这条如果照做，会误改一段本来正确的鉴权代码，还会掩盖真正的 P0（默认密钥）。

### 5.2 误报 2：`/api/v1/maps/static` 的 SVG XSS（#11）

- **OCR**：上游 `content-type` 原样回显，`image/svg+xml` 会在 API 域执行脚本 → XSS。
- **实际不可达**：
  - `maps.py:18` 先 `verify_location(loc, sig)` 验签，`sig` 由后端用密钥派生，普通用户无法控制 `loc`；
  - 图片来自高德静态地图接口（`static_map.py:54-70` → `amap_client.get_image`），高德返回 `image/png`；
  - 攻击者要触发，得让**高德**返回 `image/svg+xml`，或先拿到签名密钥。
- **建议**：改成白名单仍是对的（`ctype in {"image/png","image/jpeg","image/webp"}` 才回传，否则回 502），但**降级为顺手改**，别当成安全事件排期。

### 5.3 说对了机制、说重了影响的 2 条

| 意见 | OCR 判断 | 复核判断 |
|---|---|---|
| `get_db()` 在 `yield` 之后 commit（#81） | "每个写接口都可能 200 但回滚" | 机制属实（`fastapi/routing.py:102-107`：`await response(...)` 在退出栈关闭前执行），但**所有写路径都已显式 commit**（`users.py:48`、`conversations.py:92/121`、`skills.py:173`、`chat_contract_service.py:105/177/182/312`、`itinerary_plan_service.py:411`），当前无实际影响。建议删掉隐式 commit，避免未来新接口踩坑。 |
| CORS `*` + `allow_credentials`（#70） | high security | 项目**只用 Bearer 头，不用 Cookie**（全局 grep 无 cookie 读写）。`*` + credentials 的组合在该鉴权模型下不可被利用（攻击者站点拿不到 token），但仍是错误配置：前端若某处带 `credentials:'include'`，浏览器会因 `ACAO: *` + `ACAC: true` 直接拒收响应。**降级为建议**，一行改配置即可。 |

### 5.4 记录，暂不改（#85）

`models/conversation.py:46` 的 `lazy="select"` 在异步会话里访问 `conv.messages` 会 `MissingGreenlet`。全仓 grep：**没有任何代码访问 `conv.messages`/`conv.user`**（只有注释提到）。等真的要在异步路径里用关系属性时再改 `lazy="selectin"`，现在改属于过度设计。

### 5.5 属于"取舍"而不是"缺陷"的 3 条

- **#16 `22:00` 边界**：半开区间是主流写法；改代码会改变产品语义，改注释即可。
- **#68 `plan_id` 冗余索引**：确实冗余，但要同步 `init.sql` 并做一次 `DROP INDEX`，收益（省一点写放大）小于迁移风险，排到有迁移窗口时做。
- **#31 `tolls=0`**：`driving_skill_schema` 自己注释里承认是数据源不提供。改成 `None` 要前端一起改类型，若前端本来就不显示，可以只在文档里写明"恒 0 表示未知"。

---

## 6. 建议的修复顺序

| 批次 | 内容 | 涉及附录编号 | 预估 |
|---|---|---|---|
| **A. 安全与可用性**（先合） | 默认密钥 fail-fast、bcrypt 72 字节、DSN 转义、CORS 收紧、`str(err)` 脱敏 | #40 #71 #14 #96 #97 #41 #70 #51 | 0.5 天 |
| **B. 输入校验与错误码** | 会话 id/title/status/email、HTTPBearer 401、注册 IntegrityError | #6 #7 #8 #89 #90 #91 #98 #13 #2 | 1 天 |
| **C. 数据一致性** | ledger 键、住宿晚数、分段丢失、缓存镜像、软删除、压缩降级、记忆读失败、天气日期 | #24 #26 #27 #33 #34 #29 #30 #8/#107 #100 #57 #66 #67 | 1.5 天 |
| **D. 可观测与启动** | pool_pre_ping、amap 指标、lifespan finally、cwd、run.py、状态码检查 | #83 #103 #72 #73 #86 #87 #88 | 0.5 天 |
| **E. 批量清理** | from_orm、ConfigDict、日志惰性化、except 收窄、类型 Literal、注释 | 第 4 节全部 | 1 天 |

**合入顺序建议**：A 独立一个小 PR（方便回滚）；B、C 各一个 PR，每个 PR 带对应用例；D、E 可以合并成"清理周"。

---

## 7. 附录：108 条逐条索引

> 结论代码：**P0** 必修 · **P1** 建议 · **P2** 顺手改 · **P3** 记录不改 · **FP** 误报
> 行号为 OCR 给出的定位，已在源码中核对。

| # | 位置 | 问题 | 结论 | 处理 |
|---:|---|---|:---:|---|
| 1 | api/dependencies.py:42 | `sub` 字符串直传 UUID 列，"必然 500" | FP | 结论不成立；仍建议 `uuid.UUID()` 规范化，非法 sub 回 401 |
| 2 | api/dependencies.py:12 | `HTTPBearer()` 缺头回 403 而非 401 | P1 | `auto_error=False` + 显式 401 + `WWW-Authenticate` |
| 3 | agents/routers/chat_router.py:58-59 | 结构化输出可能为 None / 调用异常，无兜底 | P1 | `try/except` + `result is None` 兜底为非规划 |
| 4 | agents/routers/chat_router.py:44 | 返回注解 `dict \| BaseModel` 不准确 | P2 | 改 `-> RouterResult` |
| 5 | agents/routers/chat_router.py:61 | 日志 f-string | P2 | 惰性 `%s` |
| 6 | api/v1/conversations.py:25 | `title: null` 覆盖服务默认值 → 500 | P1 | `data.title or "新对话"` |
| 7 | api/v1/conversations.py:49 | 非法 `conversation_id` → 500 而非 404 | P1 | 复用 `get_owned_conversation` |
| 8 | api/v1/conversations.py:89 | `status` 任意值 + 软删会话仍可读写 | P1 | `Literal` + 查询过滤 `deleted` |
| 9 | api/v1/conversations.py:26 | `from_orm` 弃用 | P2 | `model_validate` |
| 10 | agents/routers/destination_router.py:24-25 | `None` 字段触发 ValidationError，整城被丢弃 | P2 | 模型加 `before` 校验器把 None → "" |
| 11 | api/v1/maps.py:25 | 上游 ctype 原样回传（SVG XSS） | FP | 不可达（需验签 + 高德返回 SVG）；仍建议白名单栅格类型 |
| 12 | api/v1/users.py:56 | `from_orm` 弃用（3 处） | P2 | `model_validate` |
| 13 | api/v1/users.py:47-48 | 并发注册撞唯一约束 → 500 | P1 | 捕获 `IntegrityError` → 409 |
| 14 | api/v1/users.py:43 | bcrypt >72 字节 → 500 | **P0** | schema 校验字节长度 |
| 15 | api/v1/users.py:70 | bcrypt 同步阻塞事件循环 + 账号存在性时序泄露 | P1 | `asyncio.to_thread` + 未知用户也跑一次 dummy hash |
| 16 | capabilities/base/selection.py:53 | docstring 22:00 与实现半开区间不符 | P2 | 改注释 |
| 17 | capabilities/base/selection.py:74 | 未知发车时间排到最前 | P2 | `dep_of(x) or "99:99"` |
| 18 | capabilities/base/selection.py:14 | 指向的测试文件不存在 | P2 | 补 `test_transport_selection.py` |
| 19 | capabilities/base/payload_cache.py:83 | 日志 f-string（3 处） | P2 | 惰性格式化 |
| 20 | capabilities/base/payload_cache.py:41 | 无键调用共用 `"_"` 槽位，跨会话串数据 | P1 | 键必填或缺失时跳过写入 |
| 21 | capabilities/base/payload_cache.py:27 | `name` 字段从未使用 | P2 | 用在日志里或删除 |
| 22 | capabilities/base/common.py:26-29 | `except Exception` 吞掉编程错误 | P2 | 收窄为 `(TypeError, ValueError)` |
| 23 | capabilities/base/common.py:44-45 | 空日期继续下传，烧一次查询 | P2 | 显式跳过/报错 |
| 24 | capabilities/base/transport.py:79 | ledger 以 `from→to` 为键，重复段合并 | P1 | 键带序号，或判完整改用 `texts` |
| 25 | capabilities/base/transport.py:130 | `agent_config: tuple = ()` 哨兵脆弱 | P2 | `Optional[tuple[Any, Any]] = None` |
| 26 | capabilities/driving_multi_segment/driving_flow.py:135 | `len(selections)` 判完整 | P1 | 改用 `len(texts)`（与 24 同源） |
| 27 | capabilities/driving_multi_segment/driving_flow.py:168 | 同上（提交路径） | P1 | 同上 |
| 28 | capabilities/driving_multi_segment/driving_flow.py:106 | `_any_ok` 实为 `all(...)`，文档矛盾 | P2 | 改名 `_all_ok` + 改注释 |
| 29 | capabilities/driving_multi_segment/driving_agent_tool.py:120-121 | 早返回不更新 payload 缓存 | P1 | `store/discard`，缓存始终镜像前端 |
| 30 | capabilities/driving_multi_segment/driving_agent_tool.py:129-132 | `gather` 未 `return_exceptions` | P1 | 加参数并映射为灰段 |
| 31 | capabilities/driving_multi_segment/driving_skill_schema.py:61-63 | `tolls/traffic_lights` 恒 0 | P2 | 改 `None` 表未知 |
| 32 | capabilities/train_multi_segment/__init__.py:8 | 注释说校验 segment_id，实为 option_id | P2 | 改注释 |
| 33 | capabilities/hotel_multi_segment/hotel_flow.py:85 | 1 天行程多 1 晚 | P1 | `max(days-1, 0)`，与 `booked_nights` 同改 |
| 34 | capabilities/hotel_multi_segment/hotel_flow.py:240-241 | 城市段静默消失 | P1 | 兜底 append 旧段/失败段 |
| 35 | capabilities/hotel_multi_segment/hotel_flow.py:393-394 | 提交 check-then-act 竞态 | P2 | 每会话锁 / CAS |
| 36 | capabilities/hotel_multi_segment/hotel_flow.py:207 | 文本子串匹配恢复预选，选错 | P2 | 用结构化 id 比对 |
| 37 | capabilities/hotel_multi_segment/hotel_flow.py:69 | 裸 `int()/float()` 打断住宿步 | P2 | `_safe_int/_safe_float` |
| 38 | capabilities/hotel_multi_segment/hotel_skill_schema.py:71-74 | 区间写反 → 静默空列表 | P1 | `model_validator` 归一化 |
| 39 | capabilities/hotel_multi_segment/hotel_skill_schema.py | `populate_by_name` 空操作 + `extra=ignore` 静默丢字段 | P2 | 补 `validation_alias` 或 `extra="forbid"` |
| 40 | config.py:25-26 | 默认 JWT 密钥公开 | **P0** | 生产环境 fail-fast |
| 41 | config.py:96-99 | DSN 凭据未转义 | P1 | `quote_plus` |
| 42 | capabilities/hotel_multi_segment/hotel_parser.py:133 | `None` 变字符串 `"None"` | P2 | 返回 `""` |
| 43 | capabilities/hotel_multi_segment/hotel_parser.py:164 | `nights<=0` → 除零 | P2 | `max(1, nights)` |
| 44 | capabilities/hotel_multi_segment/hotel_parser.py:280 | `price_min` 读入未用 | P2 | 下推参数或注明本地过滤 |
| 45 | core/event_stream.py:36-37 | 无关闭状态，二次迭代永久挂起 | P2 | `_closed` 标记 + 幂等 close |
| 46 | core/events.py:30 | `role` 为裸 `str`，跨端契约易错 | P2 | `Literal[...]` |
| 47 | core/memory_models.py:48-49 | 日期格式/顺序未校验 | P2 | `field_validator` |
| 48 | core/memory_models.py:64 | 预算无下界 | P2 | `Field(ge=0)` |
| 49 | capabilities/train_multi_segment/train_skill_schema.py:37-39 | `travel_date=null` → 整卡丢段 | P1 | `None` 归一为空串 |
| 50 | capabilities/train_multi_segment/train_skill_schema.py:150 | `code` 用裸 `str` | P2 | `Literal[...]` |
| 51 | core/response.py:38 | `str(err)` 回传客户端，可能泄内部信息 | P1 | 固定文案，详情只进日志 |
| 52 | core/response.py:37 | 500 兜底响应无 CORS 头 | P2 | CORS 挪最外层或补头 |
| 53 | core/response.py:73-74 | 重建响应时重复头被折叠 | P2 | 用 `raw_headers` |
| 54 | core/response.py:33 | 全局异常日志无 method/path | P2 | 补字段 |
| 55 | core/store.py:66-68 | 初始化失败泄漏连接池 | P2 | `except` 里关池 |
| 56 | core/store.py:72 | `if self.store: pass` + close 不重置 | P2 | 关池后置 None |
| 57 | core/store.py:139-141 | 读失败当空档案，下次写入覆盖真实数据 | P1 | 写路径重抛 |
| 58 | core/store.py:159-161 | 读-改-写无锁 | P2 | 每用户锁/原子更新 |
| 59 | core/store.py:234-236 | `set` 去重丢顺序，"最近 10 个"实为随机 | P2 | `dict.fromkeys` |
| 60 | core/store.py:256 | `if avg_budget:` 丢弃 0 | P2 | `is not None` |
| 61 | core/store.py:145 | 修改调用方传入对象 | P2 | `model_copy(update=...)` |
| 62 | mcp_core/servers/search_server.py:66 | `content: null` 切片崩 | P2 | `or ""` |
| 63 | mcp_core/servers/search_server.py:68 | `results: null` | P2 | `or []` |
| 64 | mcp_core/servers/search_server.py:37 | `max_results` 下界未夹 | P2 | `max(1, ...)` |
| 65 | mcp_core/servers/search_server.py:75-76 | 异常过宽 | P2 | 收窄 |
| 66 | mcp_core/servers/weather_server.py:93-95 | 日期不匹配静默返回 4 天全量 | P1 | 返回明确错误 + 可选日期 |
| 67 | mcp_core/servers/weather_server.py:30 | 无状态码检查 | P1 | `status_code != 200` 提前返回 |
| 68 | models/itinerary_plan.py:20 | 主键冗余索引 | P2 | 删 `index=True` + 同步 init.sql |
| 69 | models/itinerary_plan.py:25-26 | 无唯一约束，并发插两行 | P2 | 加 unique（需迁移） |
| 70 | main.py:80-81 | CORS `*` + credentials | P1 | 来源从配置读，去掉通配 |
| 71 | main.py:39 | 密钥检查只记日志 | **P0** | 与 #40 同一修复 |
| 72 | main.py:57 | `mcp.close()` 不在 `finally` | P1 | try/finally |
| 73 | main.py:108 | 静态目录依赖 cwd | P1 | 用 `BASE_DIR` |
| 74 | main.py:87 | CORS 注册在最里层 | P2 | 与 #52 同源 |
| 75 | models/message.py:36-37 | 无时区 `DateTime` | P2 | `timezone=True` + init.sql |
| 76 | models/user.py:30 | `Mapped[dict]` 与 `nullable=True` 矛盾 | P2 | `Mapped[dict \| None]` |
| 77 | models/user.py:32-33 | 无时区 `DateTime` | P2 | 与 #75 同源 |
| 78 | models/user.py:43 | 前向引用未导入（F821） | P2 | `TYPE_CHECKING` 导入 |
| 79 | data/cities.py:6 | docstring 与数据不符 | P2 | 改注释 |
| 80 | data/cities.py:28 | `吉林市` 唯一带"市"后缀 | P2 | 改 `吉林` |
| 81 | models/base.py:55-56 | `yield` 内 commit 在响应后执行 | P1 | 删隐式 commit（当前已全显式） |
| 82 | models/base.py:64 | `init_db()` 死代码 | P2 | 删或真正接线 |
| 83 | models/base.py:33 | 无 `pool_pre_ping` | P1 | 加 `pool_pre_ping=True`、`pool_recycle` |
| 84 | models/conversation.py:33 | 裸 `JSON` 不跟踪就地修改 | P2 | `MutableDict.as_mutable(JSON)` |
| 85 | models/conversation.py:46 | `lazy="select"` 异步下会 MissingGreenlet | P3 | 当前无人访问关系属性，暂不改 |
| 86 | app/run.py:36 | 非 Windows 无显式 loop，3.14 崩 | P1 | `new_event_loop` + finally |
| 87 | app/run.py:20 | 模块级副作用 + 策略顺序 | P2 | 策略先装，loop 放 `__main__` |
| 88 | app/run.py:37 | loop 永不关闭 | P2 | try/finally |
| 89 | schemas/conversation.py:12 | `title` 无长度约束 | P1 | `Field(max_length=200)` |
| 90 | schemas/conversation.py:17 | 更新 `title` 无上限 | P1 | 与 #89 同一修复 |
| 91 | schemas/conversation.py:18 | `status` 无 `Literal` | P1 | 与 #8 同一修复 |
| 92 | schemas/conversation.py:31-32 | `class Config` 弃用 | P2 | `model_config` |
| 93 | schemas/conversation.py:4 | 缺 `Field/Literal/ConfigDict` 导入 | P2 | 补导入 |
| 94 | scripts/migrate_static_map_urls.py:26 | 全表载入内存 | P2 | 分批流式 |
| 95 | scripts/migrate_static_map_urls.py:34-35 | 单一大事务 | P2 | 周期 commit |
| 96 | schemas/user.py:14 | 注册密码无上限 | **P0** | 与 #14 同一修复 |
| 97 | schemas/user.py:20 | 登录密码无上限 | **P0** | 与 #14 同一修复 |
| 98 | schemas/user.py:13 | `EmailStr` 254 vs 列 100 | P1 | `max_length=100` 或扩列 |
| 99 | schemas/user.py:31-32 | `class Config` 弃用 | P2 | `model_config` |
| 100 | services/chat_compress_service.py:18 | 压缩失败外溢，回复不落库 | P1 | 内部捕获，降级全文 |
| 101 | services/chat_compress_service.py:19 | `content` 可能是 list | P2 | 类型收敛 + 空值兜底 |
| 102 | services/city_service.py:13-14 | 模块级 list 按引用返回 | P2 | 返回副本 |
| 103 | services/amap_client.py:80-81 | HTTP 失败被记为 `ok` | P1 | 加 `resp.is_success` |
| 104 | services/amap_client.py:75 | `except Exception` 过宽 | P2 | `httpx.HTTPError` |
| 105 | services/amap_client.py:64 | 非 dict JSON 触发 AttributeError | P2 | `isinstance` 守卫 |
| 106 | services/amap_client.py:100-101 | 正文二次解析 | P2 | `_send` 直接返回解析结果 |
| 107 | services/conversation_service.py:39-41 | 软删会话仍可访问（授权入口） | P1 | 与 #8 同一修复 |
| 108 | services/state_writer.py:12-13 | 用异常文本匹配判断歧义 | P2 | 按异常类型判断 |

---

## 8. 附：复核时可直接使用的回归用例

| 用例 | 期望 |
|---|---|
| 默认密钥 + `APP_ENV=production` 启动 | 启动失败并给出提示 |
| 100 字节密码注册 / 登录 | 422 / 401，非 500 |
| `GET /conversations/abc` | 404，非 500 |
| `POST /conversations {"title": null}` | 200，标题"新对话" |
| 10 个并发同名注册 | 1×200 + 9×409 |
| 行程"北京 → 上海、北京、上海" | 4 段全部提交成功并推进 |
| `travel_days=1` 规划 | 无酒店段，住宿预算 0 |
| 天气查询昨天的日期 | 明确错误 + 可用日期列表 |
| mock LLM 压缩超时 | 回复仍落库（全文） |
| 502 HTML 错误页打高德接口 | `AMAP_REQUESTS{result="rejected"}` +1 |
| 密码含 `@`/`/` 的 DSN | `make_url()` 解析出正确 host/port |

---

*本报告只做静态源码复核，未连接数据库、未运行测试；带 **P0** 的两项建议按第 6 节批次 A 单独 PR 合入并补集成测试。*
