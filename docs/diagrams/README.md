# RouteMind 时序图

按"一次会话的完整时序"那种画法（泳道 + 编号步骤 + loop 框 + 黄色结论条 + 关键点）重画的五张图。

| 文件 | 讲什么 |
|---|---|
| `png/01-turn-sequence.png` | 一轮对话从进来到落库，六条通道怎么分、模型在哪一步才出现 |
| `png/02-intent-routing.png` | 意图识别的内部时序：词表 → UserIntent → 5 条门禁 → 路由模型 → 降级 |
| `png/03-statemachine-middleware.png` | 七步状态机：中间件怎么收放工具，手动确认卡在哪 |
| `png/04-direct-bypass.png` | direct / weather / lookup 三条代码直出旁路，以及失败回退 |
| `png/05-state-first.png` | 改需求/回退：代码先写状态，模型再跑一轮 |

每张图都有对应的 `.svg`（矢量，可直接改字或插进 PPT/Word）和 `.html`（浏览器打开即可看）。

## 重新生成

```powershell
cd docs\diagrams
python build_diagrams.py            # 出 SVG + HTML + PNG
python build_diagrams.py --no-png   # 只出 SVG/HTML
```

- 画图逻辑在 `build_diagrams.py`：改 `build()` 里的 `d1 ~ d5` 就能改文字和步骤顺序，坐标自动排。
- PNG 用本机 Edge 无头模式截的（2 倍分辨率），所以 `build_diagrams.py` 里写死了 Edge 路径；换机器改 `EDGE` 常量。
- 换色改文件顶部那组常量（`LANE_FILL` / `FRAME` / `NOTE_FILL` 等）。

## 和图里对应的代码

- 分流：`backend/app/services/turn_plan.py`
- 词表：`backend/app/core/intent.py`
- 路由模型与降级：`backend/app/agents/routers/chat_router.py`
- 一轮的总调度：`backend/app/services/chat_contract_service.py`
- 中间件：`backend/app/core/middleware.py`
- 三条旁路：`backend/app/services/direct_query.py`、`weather_reply.py`、`lookup_query.py`
- 改需求/回退：`backend/app/services/replan_service.py`、`destination_wish_service.py`
