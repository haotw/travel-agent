# RouteMind 旅行规划 Agent 架构与技术选型研究

> 研究日期：2026-11-25  
> 范围：RouteMind 当前实现、HelloAgents 第 13 章旅行助手、Atlas Travel Companion、JourneyPilot，以及框架官方文档。  
> 证据标准：只引用项目源码/README、官方文档和官方示例；不采用博客、媒体文章或聚合榜单。

## 1. 结论先行

1. **RouteMind 现阶段应继续采用“一个面向用户的主 Agent + 显式状态机 + 确定性领域服务”，不应整体改造成多个 Agent 自由对话。** 当前交通、住宿、预算、回退和卡片确认都共享同一份强约束状态；拆成自治 Agent 会增加 LLM 调用、上下文复制、冲突合并和调试成本。LangChain 官方也将多 Agent 的主要价值归纳为上下文管理、分布式开发和并行化，而非“Agent 越多越好”，并明确比较了额外模型调用带来的延迟/成本。[LangChain 多 Agent 官方文档](https://docs.langchain.com/oss/python/langchain/multi-agent)
2. **若要引入多 Agent，只在“需求冻结后的独立研究”上引入并行、无会话人格的 worker。** 建议先并行化景点/餐饮、天气、交通、住宿四类研究，所有 worker 读取同一个不可变 `PlanningContext`，输出强类型 `ResearchPacket`；由主图 fan-in 组装 `CandidateCatalog` 后再让单一 Planner 排程。不要让 worker 直接互聊或写业务表。JourneyPilot 的研究 packet→catalog→组合模式是最接近 RouteMind 下一阶段的参考。[JourneyPilot 架构总览](https://github.com/Lagom-TA/JourneyPilot/blob/main/docs/architecture/overview.md)
3. **LangGraph、FastAPI、MCP、PostgreSQL 都是合适选择，但职责边界必须清楚。** LangGraph 负责可恢复流程与线程状态；FastAPI 负责 API、认证与 SSE；MCP 只负责外部工具协议，不是 Agent 通信总线；PostgreSQL 是业务事实、checkpoint 和用户记忆的持久化底座。
4. **PostgreSQL 应继续作为主存储，不要为了“Agent 化”拆出多套数据库。** RouteMind 已同时使用业务表、`AsyncPostgresSaver` 和 `AsyncPostgresStore`。这与 LangGraph 官方对 thread-scoped checkpointer 和 cross-thread store 的分工一致。[LangGraph Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) 只有当语义检索的真实需求和评测收益出现后，再加 pgvector；结构化偏好不应先向量化。
5. **当前最大演进价值不在增加 Agent 数量，而在显式化状态图、候选来源、质量门和可观测性。** RouteMind 已有确定性路由指标与 DeepEval GEval，但 LLM 质检主要是事后告警。下一步应把硬约束（日期、住宿晚数、预算重算、交通时空冲突、候选来源）做成提交前的确定性门，并把每次工具调用、候选、来源、版本和成本写入可追踪结构。

## 2. RouteMind 当前实现判断

### 2.1 它实际是“单 Agent + 七步状态机”，不是 Agent 群

- 主入口通过 `create_agent()` 创建一个旅行 Agent，挂载 `TravelState`、`StepConfigMiddleware`、PostgreSQL checkpointer 和 store；没有多个自治 Agent 的独立上下文与消息通道。[travel_agent.py](../../backend/app/agents/handoffs/travel_agent.py#L39)
- `TravelState.current_step` 有七个阶段：需求、目的地、交通、住宿、餐饮、行程、预算；状态还保存用户需求、已选交通/酒店、价格账本和最终行程。[state.py](../../backend/app/core/state.py#L11)
- 中间件按 `current_step` 动态替换提示词、限制工具、检查 `requires`，因此真正的控制面是代码而不是模型自由规划。[middleware.py](../../backend/app/core/middleware.py#L205) [step_config.py](../../backend/app/agents/handoffs/step_config.py#L325)
- 交通和住宿候选由代码查询、卡片确认或自动选择；行程正文由结构化结果再由代码渲染。这是正确方向：实时事实和金额不应只靠模型自由文本。

因此，项目标题中的“多 Agent”目前更像产品愿景。更准确的架构名称是：**单一对话 Agent、步骤级工具权限、确定性领域能力、持久化状态机**。

### 2.2 通信、状态与记忆

- **请求内通信**：模型、工具和领域服务通过同一个 `TravelState` 交换数据；前端通过 SSE 依次收到 skill、assistant、itinerary、done 事件。[messages.py](../../backend/app/api/v1/messages.py#L33)
- **短期记忆**：`AsyncPostgresSaver` 保存 thread checkpoint，支持同一会话连续推进。[checkpointer.py](../../backend/app/core/checkpointer.py#L79)
- **长期记忆**：`AsyncPostgresStore` 以 `("user_profiles", user_id)` 与 `("travel_history", user_id)` 命名空间保存画像和历史，中间件读取后注入当前步骤提示词。[store.py](../../backend/app/core/store.py#L124) [middleware.py](../../backend/app/core/middleware.py#L250)
- **业务事实**：用户、会话、消息、行程清单是独立 SQLAlchemy/PostgreSQL 表；LangGraph 基础设施表由库的 `setup()` 管理。[init.sql](../../backend/init.sql#L1)

这三层应该继续分离：checkpoint 不是最终行程表，长期记忆不是聊天全文，业务表也不应承担图的中间执行态。

### 2.3 现有技术亮点与风险

亮点：

- 步骤级最小工具集减少误调用；回退会清理下游状态。
- MCP 每个服务独立客户端、失败隔离、重试与降级，避免一个 TaskGroup 拖垮全部工具。[client.py](../../backend/app/mcp_core/client.py#L163)
- 评测包含确定性的路由分类指标和三维 GEval；线上还复用相同时空冲突检查。[router_metric.py](../../backend/evaluation/router_metric.py#L16) [quality_check_service.py](../../backend/app/services/quality_check_service.py#L73)
- 外部 MCP 样本已固化为 fixtures，有利于离线回归。

主要风险：

- `current_step` 的边散落在工具和 service 中，不是显式 `StateGraph` 节点/边；流程扩展后难以一眼审计、可视化和做节点级重试。
- LLM 质量检查是交付后的异步告警，不能阻止错误计划发给用户；且 Planner 与 Judge 默认同属千问模型族，可能存在相关偏差。
- 长期记忆目前是“用户画像整块读入 prompt”；缺少来源、确认状态、更新时间/过期、冲突优先级和删除原因。
- MCP 配置中部分密钥出现在 URL 查询串；若供应商支持 header，应优先放 header，并继续做日志脱敏。

## 3. 单 Agent 与多 Agent 怎么选

### 3.1 RouteMind 的推荐判据

| 场景 | 推荐 | 原因 |
|---|---|---|
| 多轮需求澄清、卡片确认、回退/改期 | 单一主 Agent + 状态机 | 必须保持统一对话身份和规范状态 |
| 交通/住宿选择、预算核算、日期校验 | 确定性服务/工具 | 可测试、可审计，不值得多一次 LLM |
| 景点、餐饮、天气、交通、住宿资料搜集 | 并行 research worker | 相互独立、I/O 密集，适合 fan-out/fan-in |
| 最终日程编排 | 单一 Planner | 需要全局权衡预算、地理、时间和用户偏好 |
| 交付前复核 | 规则 validator + 可选 Critic Agent | 规则拦硬错，Critic 只处理软质量 |
| 开放式长时研究或跨组织协作 | 多 Agent/分布式 runtime | 上下文隔离、团队边界和独立扩缩容才产生收益 |

### 3.2 若使用多 Agent，如何通信与共享状态

推荐“编排器中心化”，而非群聊：

```text
User → Requirements Gate → immutable PlanningContext
                              ├─ attraction/food worker ─┐
                              ├─ weather worker ─────────┤
                              ├─ transport worker ───────┼→ CandidateCatalog
                              └─ hotel worker ───────────┘
CandidateCatalog → Planner → deterministic validators → optional critic → Delivery
```

通信合同：

- worker 输入只含 `run_id`、`generation`、完整需求、时间/费用上限、已批准工具和只读用户偏好；不接收整段聊天历史。
- worker 输出统一 `ResearchPacket`：`domain`、`candidates[]`、`source_url/provider`、`observed_at`、`query`、`confidence`、`errors[]`、`latency_ms`、`cost`。
- 图状态只保存结构化结果和引用，巨型原始响应存独立审计表/对象存储；State 不保存为 prompt 拼好的长文本。LangGraph 官方也建议 state 保存原始数据，提示词按需格式化。[Thinking in LangGraph](https://docs.langchain.com/oss/javascript/langgraph/thinking-in-langgraph)
- worker 不直接写 `selected_*`、不推进 `current_step`、不写用户记忆。fan-in reducer 负责去重、冲突标记、候选版本检查；Planner 只读 catalog。
- 所有写入使用 `(run_id, generation, domain)` 幂等键；用户修改需求后 generation +1，旧结果不得混入新计划。
- 用户长期记忆对 worker 只读；只有用户明确表达且经过 memory service 规范化后才写入，并保留 `source_message_id`、`confirmed_at`、`valid_until`。

需要真正消息驱动、分布式 Agent runtime 时，AutoGen Core 提供 AgentId、消息路由和运行时生命周期，但其官方文档也提示 Core 灵活但更具挑战，适合交互式、可扩展、分布式多 Agent 系统；这并不是 RouteMind 当前必需品。[AutoGen Agent Runtime](https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/framework/agent-and-agent-runtime.html)

## 4. 开源项目逐项比较

### 4.1 HelloAgents 第 13 章旅行助手

实现：四个 `SimpleAgent`（景点、天气、酒店、Planner），前三个共享一个自动展开的高德 MCP 工具，按景点→天气→酒店→Planner **串行**运行；中间结果以字符串拼进 Planner prompt。[实际源码](https://github.com/datawhalechina/hello-agents/blob/main/code/chapter13/helloagents-trip-planner/backend/app/agents/trip_planner_agent.py) [章节说明](https://github.com/datawhalechina/hello-agents/blob/main/docs/chapter13/%E7%AC%AC%E5%8D%81%E4%B8%89%E7%AB%A0%20%E6%99%BA%E8%83%BD%E6%97%85%E8%A1%8B%E5%8A%A9%E6%89%8B.md)

优点：角色和提示词边界直观；MCP 展示清楚；适合作为多 Agent 教学 demo。缺点：没有共享的强类型图状态、checkpoint 或来源目录；独立搜索本可并行却串行；`async` FastAPI 路由中调用同步 `plan_trip`；JSON 解析失败会退回包含占位景点和虚拟坐标的 fallback，生产环境有事实风险。其后训练实践给出的更成熟经验值得采纳：先固定产品协议和冻结评测集，能结构化的交给工程、能规则化的做评测，剩下的再训练。[HelloAgents 后训练实践](https://github.com/datawhalechina/hello-agents/blob/main/Extra-Chapter/Extra12-%E6%97%85%E8%A1%8C%E5%8A%A9%E6%89%8B%E5%90%8E%E8%AE%AD%E7%BB%83%E5%AE%9E%E6%88%98.md)

对 RouteMind 的意义：**学习其角色拆分，不复制其字符串串联和“失败时编造占位计划”。** RouteMind 当前的强类型状态、确定性卡片和 Postgres 记忆已明显更接近产品架构。

### 4.2 Atlas Travel Companion

实现：LangGraph 显式主图；确定性 interview gate 后，food/activity/hotel 三路并行研究，随后 logistics、compiler、critic，critic 可回环；FastAPI + SSE；PostgreSQL + pgvector 做账户、行程、偏好与带新鲜度的语义缓存。[Atlas README](https://github.com/dejan3dejan/langgraph-travel-agent)

优点：并行点选择正确；“slot gate 由代码决定”可避免模型反复追问；图结构、SSE、数据库和产品功能完整；语义缓存能降低重复研究成本。缺点：README 明确说明当前 `USE_GEMINI=False` 时研究节点缺少实时搜索 grounding，地点数据可能来自模型；critic 回环和多个 LLM 角色提高成本；pgvector 缓存需要严格的目的地、时间、新鲜度和用户约束过滤，否则会命中“语义相似但旅行条件不同”的旧结果。

对 RouteMind 的意义：可借鉴 interview gate、并行研究与 critic 的**有限回环**；不要立即复制隐式行为画像和语义缓存，先用确定性 key/cache 与来源新鲜度评测证明收益。

### 4.3 JourneyPilot

实现：需求理解与批准门 → destination researcher → transport/accommodation 并行 → typed `ResearchPacket` → `RecommendationCatalog` → Planner → 物化 Workspace → 同一事务提交 DeliveryBundle；PostgreSQL/pgvector 是最终事实，Redis 做缓存/快照，MCP 提供外部数据。[JourneyPilot 架构总览](https://github.com/Lagom-TA/JourneyPilot/blob/main/docs/architecture/overview.md) [README](https://github.com/Lagom-TA/JourneyPilot)

优点：来源、失败协议、generation、一致性、预算/截止窗口、原子交付和重启恢复边界最完整；清楚区分模型内容质量与服务端结构/资源保证；文档有 ADR 与不变量。缺点：针对单机单用户仍有较高工程复杂度；Redis、后台 job、租约、交付 bundle 等不适合在 RouteMind 当前阶段一次性照搬。

对 RouteMind 的意义：这是最值得借鉴的**目标形态**，优先复制 typed packet/catalog、来源索引、generation 和交付前结构校验，而不是先复制全部基础设施。

### 4.4 横向结论

| 项目 | 控制方式 | Agent 间通信/状态 | 持久化 | 适合借鉴 |
|---|---|---|---|---|
| RouteMind | 单 Agent + `current_step` 中间件 | 同一 `TravelState` | PostgreSQL checkpoint/store/业务表 | 强约束对话、卡片确认、回退 |
| HelloAgents | 4 个 SimpleAgent 串行 | Python 局部变量/字符串 prompt | demo 无 durable graph state | 清晰教学拆分、MCP 入门 |
| Atlas | 显式 LangGraph，多节点/多角色 | 统一 StateGraph state，研究并行 | PostgreSQL + pgvector | interview gate、并行研究、有限 critic |
| JourneyPilot | 编排图 + typed research workers | packet → catalog → workspace | PostgreSQL 最终事实 + Redis 缓存 | 来源、generation、原子交付、恢复边界 |

## 5. 关键技术选型、替代方案与边界

### LangGraph / 状态机

继续使用。它原生把 checkpointer 定义为 thread-scoped 短期记忆、store 定义为 cross-thread 长期记忆，正好匹配 RouteMind。[官方 Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) 但应逐步把隐含在工具中的阶段迁移成显式节点和条件边，以获得节点级重试、并行、可视化和版本迁移测试。

- 普通 `asyncio`/服务编排：流程少、无中断恢复时更简单。
- CrewAI Flow：适合希望快速组合 crew、事件与共享 flow state 的团队。[CrewAI Flows](https://docs.crewai.com/en/concepts/flows)
- Temporal：当规划运行数分钟到数小时、跨进程、要求崩溃后精确恢复和活动重放时再考虑；其 event history/replay 约束更重，LLM/API 调用必须放 Activity。[Temporal Workflows](https://docs.temporal.io/workflows)

### FastAPI / SSE

继续使用。RouteMind 是 I/O 密集型服务，FastAPI 的 async 模型、Pydantic schema、依赖注入和 OpenAPI 与当前实现匹配。[FastAPI async](https://fastapi.tiangolo.com/async/) [Dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/) SSE 适合单向进度流和 token 流；若将来需要客户端在同一连接持续发送控制、协作编辑或语音，再评估 WebSocket。后台长任务不能仅依赖请求进程内 `create_task`，应引入持久化 job/worker。

### MCP

保留在外部数据提供商边界。MCP 数据层基于 JSON-RPC，提供 capability discovery、tools/resources/prompts，传输层可为 stdio 或 Streamable HTTP。[MCP 架构](https://modelcontextprotocol.io/docs/learn/architecture) 优势是供应商可替换、工具发现统一；代价是额外进程/网络、schema 漂移、权限和秘密管理。内部预算、状态迁移、行程物化不要 MCP 化，直接 Python 类型接口更快、更易测试。也不要把 MCP 当作 Agent 间通信协议。

### PostgreSQL / pgvector

继续以 PostgreSQL 为唯一最终事实源：业务关系、事务、checkpoint/store、JSON 数据可在同一运维边界内管理。PostgreSQL `jsonb` 支持索引和高效处理，适合结构化但会演进的行程快照。[PostgreSQL JSONB](https://www.postgresql.org/docs/current/datatype-json.html)

- SQLite：本地 demo/单进程测试可用；多 worker、连接并发和长期运维不适合生产主库。
- Redis：适合缓存、限流、瞬时事件，不应单独承担最终行程与用户记忆。
- pgvector：只有当“相似旅行资料/研究结果复用”达到足够规模并有 freshness/filtering 评测时启用。其 HNSW 查询性能较好但建索引更慢、内存更多；IVFFlat 建索引快、内存少但召回/查询折中更弱。[pgvector README](https://github.com/pgvector/pgvector/blob/master/README.md)

### 记忆

保留“两层记忆”，但给长期记忆加治理字段：`source_message_id`、`kind`、`value`、`confidence`、`confirmed_at`、`last_used_at`、`valid_until`、`supersedes`。硬偏好（过敏、无障碍）必须显式确认；软偏好可衰减。检索先用结构化字段，再在数据量足够时加 embedding；不要把全部历史直接塞进 prompt。

### 评测

继续 DeepEval，但形成四层金字塔：

1. schema/状态迁移/金额/日期/时空等确定性单测；
2. MCP fixtures 上的工具与 parser 合约测试；
3. 冻结的端到端集：普通、多人/儿童、严格预算、多城市、无票、工具超时、回退；
4. LLM judge 只评节奏、偏好匹配、可读性等软质量，并至少定期用不同模型族或人工样本校准。

DeepEval 支持自定义指标和 CI 集成，适合作为现有基座，但不能替代业务不变量。[DeepEval GitHub](https://github.com/confident-ai/deepeval)

## 6. 建议演进路线

### P0：先补边界（1–2 周）

- 写一份正式 ADR：RouteMind 当前采用“单主 Agent + 确定性状态机”，明确何时才引入 worker。
- 为每个外部候选补 `provider/source_id/queried_at/raw_ref`；交付时生成来源索引。
- 把预算重算、天数、住宿晚数、交通段唯一性、城市/时间冲突改为提交前硬门；DeepEval 仍做后台软质检。
- 给长期记忆加来源、确认、过期和删除 API；敏感偏好默认不自动推断。

### P1：显式化 LangGraph（2–4 周）

- 把七步从 `current_step` + 工具散落跳转迁为显式节点/条件边，保留现有 state schema 和卡片接口，避免大爆炸重写。
- 引入 `run_id/generation/status/deadline/budget`；工具调用写 trace，状态写入使用幂等键。
- 为旧 checkpoint 增加 graph/schema version 与迁移/拒绝策略。

### P2：只并行研究（3–6 周）

- 先做天气、景点/餐饮、交通、住宿 worker；共享只读 `PlanningContext`，返回 `ResearchPacket`。
- fan-in 构建 `CandidateCatalog`，Planner 只从 catalog 选择；来源不足的事实标“待确认”，禁止编造 fallback。
- 配置每个 worker 的并发、超时、费用和最多重试；取消时传播到所有分支。

### P3：数据驱动增强（有证据后）

- 只有缓存命中率、错误率和延迟数据证明需要时才加 pgvector 语义缓存；先以强过滤（城市、日期窗口、人数、预算档位、provider、新鲜度）缩小候选，再做向量相似度。
- Critic 最多 1–2 次有限回环，先运行确定性 validators；记录修订前后得分和成本，无法带来稳定收益就移除。
- 多实例、分钟级后台运行、断线继续仍有明确需求时，再评估 durable job queue/Temporal，而非提前引入。

## 7. 最终建议

RouteMind 已经走过 HelloAgents demo 的关键阶段：它不是把几个 Agent 的字符串结果简单拼接，而是有强类型状态、卡片确认、确定性服务、持久化记忆和评测。最稳妥的方向不是“再加几个 Agent”，而是把当前隐式状态机显式化，并在需求冻结后增加受控的并行研究 worker。最终形态应接近 JourneyPilot 的 packet/catalog/原子交付思想，同时保持 RouteMind 当前更轻的运维体量。

一句话架构决策：**对话与最终排程保持单 Agent；研究可多 worker；通信只走强类型状态；PostgreSQL 保持唯一事实源；MCP 只在外部工具边界；硬质量由规则门保证，LLM 评测只补软质量。**
