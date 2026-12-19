# 途灵 RouteMind · Travel Agent

> 基于 **FastAPI + LangGraph + Next.js** 的多步旅行规划 Agent：从表单或自然语言出发，完成「需求收集 → 目的地 → 交通 → 住宿 → 餐饮 → 行程 → 预算」七步规划，实时调用 12306、高德、航班、酒店、搜索等 MCP 工具，并通过 SSE 把进度、交互卡片和最终结果流式推给前端。

[![Python](https://img.shields.io/badge/Python-3.13%2B-blue)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.124-009688)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.0-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![Next.js](https://img.shields.io/badge/Next.js-16-black)](https://nextjs.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791)](https://www.postgresql.org/)
[![MCP](https://img.shields.io/badge/MCP-Multi--Server-6B4FBB)](https://modelcontextprotocol.io/)

GitHub: <https://github.com/haotw/travel-agent>

---

## 项目简介

RouteMind 是一个面向真实旅行场景的 LLM Agent 平台。用户既可以填结构化表单，也可以直接用聊天表达需求；后端用 LangGraph 状态机串联七步业务流程，每一步只暴露该步骤需要的 Prompt 和工具子集，并通过 PostgreSQL Checkpointer 持久化会话状态。

和“让模型一次性生成一份行程”的做法不同，这个项目把**外部事实查询、用户确认、行程结构校验、质量评估**拆成了可验证的步骤：

- 车次/航班/酒店来自实时 MCP 工具，不让模型凭记忆编造；
- 高铁、住宿、航班、自驾以交互卡片展示，用户逐段选择；
- 行程必须通过结构校验（时段完整、内容长度、城市路线一致）；
- 支持“全程交给 AI 自动确认”的快速通道；
- 所有查询结果、卡片和最终回复都随会话落库，刷新后可恢复。

---

## 核心特性

- **七步状态机**：需求收集 → 目的地推荐 → 交通规划 → 住宿规划 → 餐饮规划 → 行程生成 → 预算汇总；支持回退清空下游字段。
- **规则优先的意图分流**：直查车票、天气、酒店/美食/景点查询、快速通道、状态机、闲聊六条通道；长句才交给模型路由，短确认和寒暄直接走确定性规则。
- **SSE 流式交互**：`assistant` / `skills` / `skill_ui` / `itinerary_plans` / `done` / `error` 事件帧，前端实时显示步骤、卡片、清单生成进度和最终回复。
- **MCP 多源工具链**：12306、高德、飞常准、酒店、Tavily 搜索，以及自建天气/搜索 MCP；单服务故障只降级自身，失败后自动重建连接。
- **交互式卡片**：多段高铁、多段住宿、多段航班、自驾路线；支持段级重查、候选版本校验和查询时间展示。
- **行程生成与校验**：结构化逐日行程、交通日时段注入、路线外城市删除、按天底稿合并的局部重写、行程清单生成。
- **行程质量评估**：从行程完整度、需求匹配度、真实性三个维度做 LLM-as-a-Judge 评估，离线用正反样本校准。
- **多用户隔离**：JWT 鉴权，会话/消息/清单按用户归属校验，长期记忆按 `user_id` 命名空间存储。
- **可观测性**：Prometheus `/metrics`、通道级指标接口 `/api/v1/metrics/channels`，以及每个会话节点的耗时 trace。

---

## 系统架构

```text
┌──────────────────────────────────────────────┐
│  Browser (Next.js 16 + React 19 + Redux)     │
│  聊天 / 表单 / 交互卡片 / 行程清单           │
└──────────────────────┬───────────────────────┘
                       │ HTTP JSON / SSE
                       ▼
┌──────────────────────────────────────────────┐
│  FastAPI (Python 3.13)                       │
│  /api/v1/messages  /api/v1/skills/*          │
│  JWT 鉴权、会话归属校验、SSE StreamingResponse│
└───────┬──────────────────────┬───────────────┘
        │                      │
        ▼                      ▼
┌───────────────┐      ┌──────────────────────┐
│  意图分流     │      │  LangGraph Travel    │
│  turn_plan    │─────▶│  Agent 状态机        │
│  direct/weather│      │  StepConfigMiddleware│
│  /lookup/...  │      │  七步 Prompt + 工具  │
└───────────────┘      └───────┬──────────────┘
                               │
          ┌────────────────────┼────────────────────┐
          ▼                    ▼                    ▼
   ┌─────────────┐      ┌─────────────┐      ┌─────────────┐
   │ MCP Clients │      │ PostgreSQL  │      │ Prometheus  │
   │ 12306/高德  │      │ 业务表 +    │      │ /metrics    │
   │ 航班/酒店   │      │ Checkpointer│      │ 通道指标    │
   │ 搜索/天气   │      │ + Store     │      └─────────────┘
   └─────────────┘      └─────────────┘
```

### 技术栈

| 层 | 技术 |
|---|---|
| 后端框架 | Python 3.13、FastAPI 0.124、Uvicorn、Starlette `StreamingResponse` |
| Agent 编排 | LangChain 1.2、LangGraph 1.0、`langgraph-checkpoint-postgres` |
| LLM | OpenAI 兼容接口（默认学校网关的 Qwen 模型）；DeepSeek / EVAL 裁判模型可选 |
| MCP | `langchain-mcp-adapters`、`fastmcp`；本地 stdio 服务 + 远程 HTTP 服务 |
| 数据层 | PostgreSQL、SQLAlchemy 2、asyncpg、psycopg pool、LangGraph Store |
| 前端 | Next.js 16、React 19、TypeScript、Redux Toolkit、Tailwind CSS |
| 可观测 | Prometheus Client、LangSmith（可选） |

---

## 目录结构

```text
travel-agent/
├── backend/
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口、路由注册、/metrics
│   │   ├── run.py                  # Windows/Linux 启动脚本（Selector 事件循环）
│   │   ├── config.py               # pydantic-settings 配置
│   │   ├── api/v1/                 # users / conversations / messages / skills /
│   │   │                           # itinerary_plans / cities / maps / metrics
│   │   ├── agents/                 # Travel Agent、router、分步中间件配置
│   │   ├── capabilities/           # train / hotel / flight / driving 多段能力
│   │   ├── core/                   # state / middleware / checkpointer / store /
│   │   │                           # events / event_stream / response / metrics
│   │   ├── mcp_core/               # MCP 客户端管理器、自建 MCP 服务
│   │   ├── models/                 # users / conversation / message / itinerary_plan
│   │   ├── schemas/                # API 请求/响应结构
│   │   ├── services/               # 意图分流、SSE 调度、行程、质检、指标等
│   │   └── tools/                  # 状态推进、行程校验、长期记忆、MCP 工具封装
│   ├── evaluation/                 # 路由/行程评测、真实全流程 E2E、并发基准
│   ├── tests/                      # 单元测试、离线回归、假 LLM
│   ├── init.sql                    # PostgreSQL 业务表初始化
│   ├── pyproject.toml              # Python 依赖
│   ├── uv.lock
│   └── .env.example
└── frontend/
    ├── app/                        # Next.js App Router 页面
    ├── components/                 # 聊天、表单、技能卡片、行程展示
    ├── store/                      # Redux slices（SSE 消费在 chatSlice）
    ├── lib/                        # API 封装、类型、持久化
    ├── package.json
    └── next.config.js
```

---

## 快速启动

### 环境要求

- Python **3.13+**
- [uv](https://docs.astral.sh/uv/)
- Node.js **20+** 与 npm
- PostgreSQL（建议 16）
- Docker 可选（仅用于快速起数据库）

### 1. 准备 PostgreSQL

方式一：Docker

```bash
docker run -d --name routemind-pg \
  -e POSTGRES_DB=travel_planner_db \
  -e POSTGRES_USER=travel_user \
  -e POSTGRES_PASSWORD=routemind \
  -p 5432:5432 \
  postgres:16
```

方式二：使用本机 PostgreSQL，手动创建数据库和用户。

然后初始化业务表：

```bash
cd backend
psql -h localhost -p 5432 -U travel_user -d travel_planner_db -f init.sql
```

> PowerShell 下可以用：`Get-Content .\init.sql | docker exec -i routemind-pg psql -U travel_user -d travel_planner_db`
>
> `init.sql` 只建 4 张业务表（`users` / `conversation` / `message` / `itinerary_plans`）；LangGraph 的 `checkpoints`、`store` 等表由首次运行时自动创建。

### 2. 配置后端环境变量

```bash
cd backend
uv sync
cp .env.example .env
```

Windows PowerShell：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，至少配置：

```dotenv
# LLM（默认是学校 OpenAI 兼容网关；换成自己的即可）
QWEN_API_KEY=your_key
QWEN_MODEL_NAME=qwen3.8-chat
QWEN_BASE_URL=https://api.llm.ustc.edu.cn/v1

# 数据库
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=travel_planner_db
POSTGRES_USER=travel_user
POSTGRES_PASSWORD=routemind

# JWT（至少 32 位随机字符）
JWT_SECRET_KEY=replace-with-a-random-secret

# 外部 MCP / 数据源
AMAP_API_KEY=your_amap_key
TAVILY_API_KEY=your_tavily_key
VARIFLIGHT_API_KEY=your_variflight_key
AIGOHOTEL_MCP_API=your_aigohotel_key
# 可选：阿里云百炼 WebSearch
BAILIAN_API_KEY=
```

补充说明：

- `DATABASE_URL` 不生效，连接串由 `POSTGRES_*` 拼出来；
- `DEEP_SEEK_API_KEY`、`EVAL_API_KEY`、`LANGSMITH_API_KEY` 用于长文压缩、质检/评测裁判和链路追踪，可按需配置；
- 12306 MCP 通过 `npx` 启动，需要机器上有 Node/npm；后端启动时会自动拉起 MCP 服务；
- 高德、Tavily 通常有免费额度，飞常准/酒店服务为商业 API，按自己的账号和用量计费。

### 3. 启动后端

```bash
cd backend
uv run python -m app.run
```

> 推荐用 `python -m app.run`：Windows 下它会显式设置 `SelectorEventLoop`，避免 psycopg 在 Proactor 事件循环上报错。

启动成功后：

- 健康检查：<http://127.0.0.1:8000/>
- API 文档：<http://127.0.0.1:8000/docs>
- Prometheus 指标：<http://127.0.0.1:8000/metrics>

日志里应能看到：

```text
✅ MCP 工具隔离加载完成: ... 个（6/6 服务在线）
INFO: Uvicorn running on http://0.0.0.0:8000
```

单个 MCP 服务失败不会阻止启动，只会跳过该服务的工具并在后续请求中自动重试。

### 4. 启动前端

另开一个终端：

```bash
cd frontend
npm install
npm run dev
```

打开 <http://localhost:3000>，注册/登录账号后即可开始规划。

前端默认请求 `http://127.0.0.1:8000`；如果后端地址不同，可以在登录面板里修改，或设置浏览器 `localStorage` 的 `routemind_api_base`。生产构建：

```bash
npm run build
npm run start
```

---

## 使用流程

1. 注册/登录并创建会话；
2. 填规划表单（出发地、日期、天数、人数、预算、交通、住宿、餐饮等）或直接聊天；
3. 后端按步骤推送 `skills` / `skill_ui` / `assistant` / `itinerary_plans` 事件；
4. 在卡片里选择车次/航班/酒店并提交，流程自动继续下一步；
5. 行程生成后输出逐日行程、预算明细和行程清单；
6. 勾选“全程交给 AI 自动确认”可走快速通道，后端并行收集、代码打分选定、生成结构化行程并回写状态；
7. 支持中途修改：改天数、换交通、换酒店、按天重写、重新查询等。

---

## SSE 协议与接口

`POST /api/v1/messages` 和卡片提交接口返回 `text/event-stream`，每帧格式：

```text
data: {"role":"assistant","content":"正在为您规划行程…","code":null}

```

事件类型：

| role | content | 说明 |
|---|---|---|
| `assistant` | string | 等待提示、聊天分片、最终回复 |
| `skills` | `{"skill_name","title","desc"}` | 当前步骤状态 |
| `skill_ui` | `{"skill_name","data"}` | 交互卡片数据 |
| `itinerary_plans` | `{"status","id","message"}` | 行程清单生成进度 |
| `done` | `"finish"` | 本轮结束（带 `code`） |
| `error` | string | 业务错误 |
| `end` | — | 连接级结束 |

主要接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/users/register` | 注册并返回 JWT |
| POST | `/api/v1/users/login` | 登录 |
| GET | `/api/v1/users/me` | 当前用户 |
| GET/POST | `/api/v1/conversations` | 会话列表 / 新建会话 |
| POST | `/api/v1/messages` | 发送消息，SSE 返回 |
| GET | `/api/v1/messages?conversation_id=...` | 拉取历史消息 |
| GET | `/api/v1/itinerary-plans/{plan_id}` | 获取行程清单 |
| POST | `/api/v1/skills/{skill_name}/submit` | 提交卡片选择，SSE 续跑下一步 |
| POST | `/api/v1/skills/train_multi_segment/requery` | 高铁段级重查 |
| GET | `/api/v1/cities` | 城市列表 |
| GET | `/api/v1/maps/static` | 签名校验的地图封面代理 |
| GET | `/api/v1/metrics/channels` | 通道级统计（p50/p95、降级率、节点耗时） |
| GET | `/metrics` | Prometheus 指标 |

---

## 测试与评测

单元测试不调用真实模型：

```bash
cd backend
uv run pytest tests -q
```

离线回归（假 LLM，不依赖外部 API）：

```bash
uv run python tests/offline/run_offline.py
```

真实模型评测会消耗配额、速度较慢：

```bash
# 意图路由评测
uv run pytest evaluation/test_router.py -q

# 通道分流评测（打印混淆矩阵）
uv run pytest evaluation/test_channel.py -s -q

# 真实全流程：需要后端已在 8000 端口运行
uv run python -m evaluation.e2e_full_flow --transport driving
```

E2E 脚本会注册临时用户、用真实模型/MCP 走完表单到预算的全流程，并校验行程清单和预算是否生成；`--transport` 可选 `driving` / `train` / `flight`。真实 12306 和航班数据依赖外部服务可用性。

---

## 关键实现说明

### 意图分流

1. 表单提交、卡片续跑走确定性入口；
2. 单查车票、天气、酒店/美食/景点查询走代码通道；
3. 中途短回答、确认语、寒暄走确定性规则（不调模型）；
4. 剩余长句才调用轻量意图路由，输出 `PLAN|理由` 或 `CHAT|理由` 单行文本；
5. 路由超时/失败按词表、会话步骤、历史消息降级，不会阻塞整轮请求。

### 行程生成与校验

- 模型提交逐日结构化行程，代码校验时段、字数、路线城市和交通日时段；
- 首次缺时段/过短时保留 `itinerary_draft`，只让模型补交有问题的天，下次按 `day` 合并；
- 写到路线外的条目由代码删除并标记，不再整份重写；
- 校验通过后生成 `itinerary_plans` 清单记录和地图封面。

### 并发与隔离

- 同一会话用 `asyncio.Lock` 串行（普通消息、卡片提交、段级重查共用）；
- 不同会话并行；SSE 用后台任务 + `asyncio.Queue` 解耦；
- 一轮内多段车次/航班/酒店/天气用 `asyncio.gather` 并行；
- 高德接口有 `AMAP_QPS` 闸门；
- 每请求独立数据库 Session，连接池 `pool_size=10, max_overflow=20`；
- 当前锁、缓存和待补查询在进程内；多 worker/多实例部署时需要把会话锁、缓存、QPS 闸门挪到 Redis 或数据库。

### 多用户隔离

- 所有会话、消息、清单、卡片提交先做 `user_id` 归属校验；
- LangGraph 状态按 `conversation_id` 作为 `thread_id`；
- 长期记忆按 `user_id` 命名空间存 `user_profiles` 和 `travel_history`；
- 交通候选缓存、直查待补信息、卡片提交缓存都按 `conversation_id` 隔离。

---

## 已知限制

- 默认按单进程运行；多实例需要分布式会话锁、共享缓存和跨进程 SSE 推送；
- SSE 目前没有心跳和事件重放，长任务可能遇到代理超时，断线后通过历史消息恢复最终结果；
- `EventStream` 是无界队列，消费慢时缺少背压；
- 标准 SSE 认证用 `fetch` 带 JWT，不使用原生 `EventSource`；
- 12306 MCP 是非官方数据源，可能受反爬和接口变化影响；生产使用请替换为合规、稳定的数据源。

---

## 相关文档

- 原始架构研究：`docs/architecture/travel-agent-architecture-research.md`
- 后端配置模板：`backend/.env.example`
- 数据库初始化脚本：`backend/init.sql`
