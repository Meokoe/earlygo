# EarlyGo

<img src="web/assets/earlygo-mark.svg" width="76" alt="EarlyGo Logo" />

EarlyGo 是一个提前出行规划智能助手。给定到达时间，它告诉你最晚几点出发、怎么走、花多少钱，保证赶得上。

![EarlyGo React 界面预览](docs/earlygo-react-preview.jpg)

## 启动

需要 Python 3.11 或更新版本。安装项目后，可复制 [.env.example](.env.example) 为 `.env` 配置密钥。结构化请求和本地 RAG 可独立于 OpenAI 运行，自然语言解析使用 `OPENAI_API_KEY`。高德和飞常准分别使用 `AMAP_API_KEY`、`VARIFLIGHT_API_KEY`。12306 MCP 由安装包通过 stdio 启动。

```powershell
python -m pip install -e .
reverse-trip doctor
reverse-trip plan "明天09:00到达福州某医院主入口，从福州某小区南门出发" --format json
reverse-trip plan --request request.json --format json
```

`--request` 读取 `PlanRequestDraft` JSON。`origin`、`destination` 是含 `text`、可选 `city` 和 `exact` 的地点对象。`arrival_clock` 用 `HH:MM`，按班次规划同时提供 `arrival_date`。`hotel` 非空表示先去酒店，`transport.preferred_modes` 是按优先级排列的方式 ID。可用方式在 [planning.toml](reverse_trip/config/planning.toml) 中注册。

规划默认使用 `PLAN_DATA_MODE=cache`，优先回放本地 `.reverse-trip/regression-capture.json`。本地录制缺失时使用仓库附带的 A、B、C1 脱敏样例，以录制时间为基准重新计算。样例仅保留公开地点、班次和规划所需字段。录制范围之外的查询会提示 `cache_miss`。回放只接受结构化请求，RAG 使用本地模型与索引。验证真实接口时在 `.env` 设置 `PLAN_DATA_MODE=live`，或用 PowerShell 的 `$env:PLAN_DATA_MODE = 'live'` 覆盖当前进程环境。恢复回放可设为 `cache`。

## L1 本地 Web

Windows 首次使用时，在项目根目录创建 `.venv` 并安装 Web 依赖。已有 `.venv` 可以直接使用。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

双击 [start.bat](start.bat) 即可。每次启动会自动停止正在监听 8000 或 8501 的进程，确认端口释放后再依次启动 FastAPI 和 Streamlit。两项健康检查通过后会打开默认浏览器。停止时请关闭两个服务窗口，或在每个服务窗口按 Ctrl+C。启动窗口保留进度，按任意键即可关闭。

也可以在激活虚拟环境后，用以下命令在同一个窗口运行两个服务。

```powershell
python web/serve.py
```

访问 [EarlyGo](http://localhost:8501) 或 [FastAPI 接口文档](http://localhost:8000/docs)。使用 `web/serve.py` 时按一次 Ctrl+C 即可停止两个进程。页面默认打开空白自定义行程，填写起点、目的地和到达日期时间即可提交。交通模板仅设置交通偏好和可用方式，城市和枢纽由系统自动识别。录制回放模式可通过「回放样例」主动载入 A、B、C1 验收行程。 [A 用例页面截图](docs/l1-case-a-dark.png)

手机和电脑接入同一个局域网后，在电脑上关闭已有的 EarlyGo 实例。运行 `python web/serve.py --lan <本机局域网IPv4>`，再在手机浏览器打开 `http://<本机局域网IPv4>:8501`。做回放验收时可先在 PowerShell 设置 `$env:PLAN_DATA_MODE = "cache"`。`--lan` 会将页面和规划接口开放给该局域网，建议只在可信网络临时使用。地图选点使用实时数据模式。浏览器的当前位置定位需要 HTTPS 或本机地址。

铁路候选从所属区县、市以及地点周边 50 公里搜索，附近的外市车站也可入选，站名和站码由 12306 核对。机场候选默认搜索地点周边 150 公里有定期客运的机场。每端每种方式默认最多使用 3 个候选，手动指定的枢纽会限定搜索。结果可以比较各到达枢纽和可行接驳方式的完整方案。

通过 Tailscale Funnel 访问时，在电脑上将 Caddy 加入 PATH，或把便携版放到 `.reverse-trip/bin/caddy.exe`。关闭已有的 EarlyGo 服务，在项目虚拟环境中运行 `python -m web.serve --proxy`，再把 Funnel 指向 `8080`。页面、规划接口和地图通过同一个 HTTPS 地址提供。本机也可以打开 [统一入口](http://127.0.0.1:8080)。电脑关机或休眠时，公网入口暂时不可用。

起点、目的地和选填的酒店名称都有地点建议，可点选，也可保留输入。提交后若仍有多个可能地点，页面会请你确认。实时模式还可从高德地图给起点和目的地选点，或在浏览器授权后把当前位置填为起点。回放模式只从录制里查地点建议。查看方案后，点「返回修改行程」可以继续编辑已经填写的内容。

使用 JSON 接口时可读取 `place_choices`，并在原地点输入中传入选中候选的 `match_id`。

`GET /health` 返回运行状态与数据模式。`POST /plan` 接受已解析的 `PlanRequest` 和 CLI 的 `PlanRequestDraft`，响应为相同的 `PlanResult` JSON，响应头 `X-Plan-Data-Mode` 标明模式。更改 `.env` 中的模式后重启。可用 `REVERSE_TRIP_DATA` 指向自己的本地录制和 RAG 数据目录。`doctor` 用于独立探测真实接口。

实时模式在 FastAPI 启动时预热一次 12306 MCP，站名在内存中查询，车次和有效席别票价优先一次返回。高德和 12306 默认直连。网络需要系统 HTTP 代理时，在 `.env` 中设置 `PLAN_CN_USE_PROXY=1`。

A 用例性能实测使用相同的已解析起终点、自动选站和 10:30 到达锚点。连接复用、车站缓存、合并查价及直连调整后，单次真实规划由 90.39 秒超时降至 11.87 秒，返回 4 个方案。该次测试触及候选查询预算，结果标为部分核实。

`doctor` 可按指定日期实测铁路及航班，也可查询指定起终点的打车估价。以下命令只查数据。

```powershell
reverse-trip doctor --date 2026-12-12 --rail FZS WBS --flight FOC PKX --taxi 福州市 三坊七巷 福建省立医院
```

## 实现与扩展

| 目录 | 职责 |
|---|---|
| `models/` | 请求、地点、工具结果、`TimeNode`、证据和版本化 JSON |
| `chains/` | LangChain 结构化解析、地点消歧和日期归一化 |
| `agents/` | LangGraph 并行双方案、调用预算、证据派发和结果汇合 |
| `engine/` | 纯 Python + Pydantic 的时间约束、缓冲、跨日、等待和费用累计 |
| `tools/` | 平级 LangChain Tools 和只读数据适配器 |
| `services/` | MCP 客户端、配置、文本输出 |
| `rag/` | 真实语料、ChromaDB、查询改写、实体过滤和 Cross-encoder 重排 |

新增城市从真实上游数据发现点位和枢纽，需要时补别名与站点索引。新增班次方式实现注册适配器，返回相同的 `ScheduledService`，并配置枢纽类型和缓冲策略。引擎根据时刻、费用和 `mode` 配置计算。城市和线路示例只出现在语料、说明或验收输入里。

房价从日期和房型相关的可靠报价获取，暂无报价时显示「未核实」。累加费用保留已知小计和未核实段，缺失值用 `null` 表达。路线估算、查询时价格和规划缓冲分别溯源。数据源提供且通过规则校验的平台链接可透传，缺失时使用同平台搜索页。

## 产品分层方案

- **本质层（引擎）** 根据到达锚点倒推最晚出发时间及完整时间轴。所有满足约束的方案均为合法输出，包括跨日方案。等待长短不作为删除可行方案的条件。
- **推荐层（展示）** 依据省时、省钱或稳妥偏好对可行方案排序。默认突显推荐方案，其余作为备选保留。推荐顺序与引擎输出的完整性相互独立。
- **跨日方案** 保留在方案集合中。等待超过 2 小时的方案可以排在其他推荐之后。时间轴应标「长等待，需用户决策」，并列出安排过夜、调整到达锚点、换日期等选项。过夜住宿费用单独核算。

以上推荐规则为产品设计。CLI 当前在方案生成后补充说明，包括同班次等待、酒店停靠假设和跨日住宿口径。

## RAG

每个软节点有 10 条真实可溯源的文本记录。证据条目标出链接和摘要，历史活动资料不用于当前风险判断。按酒店候选排序、接驳风险、酒店停靠可行性三处触发。检索结果只用于候选排序、引用和风险说明。

```powershell
reverse-trip rag-ingest
reverse-trip rag-eval
```

默认用 FastEmbed 加载中文向量模型和 BGE Cross-encoder，可从工作区本地模型目录读取。下载失败时可在 `.reverse-trip/models/embedding` 放置 Qdrant BGE 小型中文 ONNX 文件，在 `.reverse-trip/models/reranker` 放置 BGE base ONNX Cross-encoder 文件，也可配置 `RERANK_URL`。本机评估使用从 ModelScope 镜像下载并校验的模型文件。小规模评估包含 6 条正向查询和 1 条跨区域检查，覆盖 Hit@3、MRR、跨区域命中和平均延迟。

## 首版验收

| 用例 | 通过条件 |
|---|---|
| A 跨城先去酒店 | 从目标锚点反推至酒店、到达站、铁路班次及出发地。票价、余票、接驳均有真实来源。房价可标「未核实」。另验证跨日或搜索窗口内无可行班次。 |
| B 同城 | 公交、地铁、打车各展示路线、耗时和双方案。公交、地铁费用必须有真实来源。打车优先显示真实估价，字段缺失允许标「未核实」。 |
| C1 飞机优先 | 确认真实航班与状态，完成机场缓冲和两端接驳的反向链路。舱位报价按实际匹配结果展示，报价不可得时标「未核实」并保留链路。另验证跨日或搜索窗口内无可行班次。 |

推进顺序为实测三个数据源契约、定稿模型和 CLI、联通引擎及编排、验证 RAG、使用真实数据执行端到端验收。数据源联调重点为 12306 票价与余票的精确区间及席别关联、飞常准航班状态与报价匹配、高德打车估价字段。

12306 MCP 已完成一组真实车次的票价和余票关联。高德使用开通路径规划和 POI 搜索的 Web 服务 Key。先用 `doctor --taxi` 单独探测估价，再依次验证高德接驳层、B、A、C1。每条核对时序、单段及累计费用、来源和不确定性。有效的高德 Key 即可启动前 3 项，C1 还需要飞常准 Key。 [高德 Web 服务 Key 文档](https://lbs.amap.com/api/mcp-server/create-project-and-key) · [飞常准 Aviation MCP 文档](https://ai.variflight.com/zh/docs/aviation)

本地测试可运行 `python -m unittest discover -s tests -v`。其中 A、B、C1 的 CLI 合同测试只替换数据边界，验证真实 CLI 的文本和 JSON Schema，包括 A/C1 跨日及无班次，以及 B 的打车费用缺失。安装开发测试依赖可使用 `python -m pip install -e '.[test]'`。 [RAG 过滤对照记录](reverse_trip/rag/EVALUATION.md)

[MVP 验收一页纸](ACCEPTANCE_SUMMARY.md)汇总 A、B、C1 的通过条件、实测数据和额度。[实时验收记录](ACCEPTANCE.md)保留接口探测、逐段费用和回归细节。

## 已知取舍

前端选点弹窗的地图，用的是后端 `GET /places/map` 拼出的 1024×768 静态图，不用高德 JS SDK。
三条理由：浏览器不持有任何 provider 密钥；`PLAN_DATA_MODE=cache` 时能零外部请求跑通；
换 SDK 只换来拖动手感。代价（换帧重绘、命令式 DOM 包在 useEffect 里）与「何时该换」的判据，
见[前端 README 的「已知取舍」](frontend/README.md#已知取舍)。
