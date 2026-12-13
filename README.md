<p align="center">
  <img src="web/assets/earlygo-mark.svg" width="88" alt="EarlyGo 云朵路线标志">
</p>

<h1 align="center">EarlyGo</h1>

<p align="center"><strong>提前出行规划智能助手</strong></p>
<p align="center">每时每刻，准时到达</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#开发与贡献">开发与贡献</a> ·
  <a href="LICENSE">MIT 许可证</a>
</p>

知道几点必须到达，却不确定几点该出门？输入起点、目的地和希望到达的时间，EarlyGo 会给出最晚出发时刻、每段怎么走以及预计花费。你可以规划同城接驳、跨城铁路和航班，也可以把去酒店放行李纳入行程。

![EarlyGo 桌面规划表单，已载入铁路与酒店回放样例](docs/screenshots/earlygo-form.jpg)

## 主要能力

- **按到达时刻规划**。结合两端接驳、班次时刻和进出站缓冲，计算可行路线与最晚出发时间。
- **对比多种走法**。在已查到的行程间切换，查看稳妥和紧凑方案分别需要预留多久。
- **查看费用与依据**。时间轴按出发顺序显示单段及累计费用。估价、未核实段和过夜住宿分别说明，可展开原因、来源和证据。
- **从地点开始**。支持地址联想、歧义确认，以及实时模式下的地图选点与当前位置。可选填交通偏好、指定枢纽或酒店。

| 桌面 · 铁路与酒店 | 手机 · 同城地铁 |
| --- | --- |
| [<img src="docs/screenshots/earlygo-result.jpg" width="700" alt="桌面方案页并排展示稳妥与紧凑方案、班次及费用">](docs/screenshots/earlygo-result.jpg) | [<img src="docs/screenshots/earlygo-mobile.jpg" width="235" alt="手机方案页提供行程下拉、最晚出发时间和地铁费用">](docs/screenshots/earlygo-mobile.jpg) |

截图来自仓库附带的公开回放样例，图中的时刻与价格对应录制数据。

## 快速开始

准备 Python 3.11+ 和 Node.js 24。默认回放模式可在没有接口密钥的情况下体验。

### 启动后端

```bash
git clone https://github.com/Meokoe/earlygo.git
cd earlygo
python -m venv .venv
```

激活虚拟环境。Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`。macOS 或 Linux 使用 `source .venv/bin/activate`。随后在仓库根目录执行。

```bash
python -m pip install -e ".[web]"
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

### 启动网页

另开一个终端，在仓库根目录运行以下命令，然后打开 Vite 打印的地址，通常为 `http://localhost:5173`。

```bash
cd frontend
npm ci
npm run dev
```

从「载入回放样例」选择 **A 铁路与酒店**、**B 同城接驳**或 **C1 航班**，点击「查看出行方案」。

### 数据模式

| 模式 | 适用场景 | 配置 |
| --- | --- | --- |
| `cache` | 体验、开发与回归 | 默认使用本地录制数据，仓库附带 A、B、C1。自定义查询需要对应录制。 |
| `live` | 查自己的行程 | 复制 [`.env.example`](.env.example) 为 `.env`，设 `PLAN_DATA_MODE=live`，填写所需密钥并重启后端。 |

实时地点和市内路线使用 `AMAP_API_KEY`，航班使用 `VARIFLIGHT_API_KEY`，铁路由 12306 MCP 提供。网页和结构化 JSON 规划可独立于 OpenAI 运行，CLI 的自然语言输入需配置 `OPENAI_API_KEY`。

## 系统架构

React 提供输入和结果展示。FastAPI 与 CLI 共用请求模型、LangGraph 编排和纯 Python 规划引擎。实时查询与录制回放共用数据适配层。

```mermaid
flowchart LR
    WEB["React 网页"] --> API["FastAPI /plan"]
    API --> REQUEST["结构化请求与地点解析"]
    CLI["CLI"] --> REQUEST
    REQUEST --> AGENT["LangGraph 规划编排"]
    AGENT --> ENGINE["确定性引擎"]
    AGENT --> TOOLS["LangChain 工具与数据适配"]
    TOOLS --> LIVE["12306 MCP / 高德 / 飞常准"]
    TOOLS --> CACHE["录制响应回放"]
    AGENT --> RAG["RAG · 酒店与接驳证据"]
    ENGINE --> RESULT["PlanResult · 时间轴与费用"]
    RAG -.-> RESULT
```

### 核心构造

跨城行程从目的地逐段确定上一步的最晚时刻，再核对班次与接驳。稳妥和紧凑使用同一引擎、不同缓冲配置。同城行程可以直接从到达时刻计算当地接驳。

```mermaid
flowchart LR
    TARGET["希望到达的时刻"] --> END["目的地接驳与可选酒店停靠"]
    END --> TRAIN["到达枢纽与可行班次"]
    TRAIN --> BUFFER["检票 / 值机缓冲"]
    BUFFER --> FIRST["出发地到枢纽"]
    FIRST --> START["最晚出发时刻"]
    TARGET -->|同城| LOCAL["公交 / 地铁 / 打车 / 步行"]
    LOCAL --> START
```

RAG 仅在酒店排序、停靠可行性和接驳风险等环节补充证据。规划时间由引擎根据时刻、接驳和缓冲计算。 [RAG 评估与索引说明](reverse_trip/rag/EVALUATION.md)

| 模块 | 职责 |
| --- | --- |
| [`frontend/`](frontend/) | React、Vite 和 Tailwind 界面、地点选择、方案与费用展示 |
| [`api/`](api/) | FastAPI 路由、请求处理和数据模式 |
| [`reverse_trip/agents/`](reverse_trip/agents/) / [`chains/`](reverse_trip/chains/) | 任务编排、意图解析、地点归一化 |
| [`reverse_trip/engine/`](reverse_trip/engine/) / [`models/`](reverse_trip/models/) | 到达约束、跨日与费用、结构化结果 |
| [`reverse_trip/tools/`](reverse_trip/tools/) / [`rag/`](reverse_trip/rag/) | 数据源适配与证据检索 |
| [`web/`](web/) | Streamlit 界面，可用 `python -m web.serve` 启动 |

## 开发与贡献

### API 与 CLI

启动后端后，`GET /health` 可查数据模式，`GET /examples` 提供可提交给 `POST /plan` 的样例。Swagger 界面位于 `http://localhost:8000/docs`。CLI 可用 `reverse-trip plan --request request.json --format json` 运行同一份结构化请求。

### 生产部署

生产构建通过 `npm run build` 生成 `frontend/dist/`。静态服务与 FastAPI 使用同源时，把 `/health`、`/examples`、`/plan` 和 `/places/*` 转发给后端。 [前端配置](frontend/README.md)

### 已知取舍

地图选点使用后端静态图，供应商密钥留在后端。前端在拖动和缩放时移动现有图帧，需要新图时再从后端加载。替换图帧会产生一次重绘。 [地图实现与取舍](frontend/README.md#已知取舍)

### 本地测试

在 `frontend/` 下运行检查。`test:costs` 使用已激活的项目 Python 虚拟环境，对照网页可见的 A 样例费用。

```bash
npm run lint
npm test
npm run test:costs
```

提交问题时，可以附数据模式、出现问题的界面及最小复现。仓库采用 [MIT 许可证](LICENSE)。 [问题反馈](https://github.com/Meokoe/earlygo/issues) · [验收摘要](ACCEPTANCE_SUMMARY.md) · [数据源实测记录](ACCEPTANCE.md) · [界面资产](docs/ASSETS.md)
