# EarlyGo 前端

React 19 + Vite + Tailwind v3，对接项目的 FastAPI。

## 开发

```bash
npm install
npm run dev            # 需要后端已在 8000 端口运行
```

## 构建

```bash
npm run build          # 产物在 dist/，由后端或静态服务器托管
```

## 说明

- 地点联想与地图选点是旧版 Streamlit 前端的 1:1 移植，规格见仓库根目录 web/。
- 地图用后端静态图拼接（不用高德 JS SDK）的原因与代价，见下方「已知取舍」。
- `VITE_API_URL` 可选。开发默认 `http://127.0.0.1:8000`。生产默认使用同源，需将 `/health`、`/examples`、`/plan` 和 `/places/*` 转发给 FastAPI。

## 费用回归

在 `frontend/` 运行 `npm exec --yes --package=vitest@5.1.2 -- vitest run --globals tests/planDisplay.test.js`。
测试逐项对照 A 回放的 6 个变体、54 个节点。项目根目录下可用
`python -B -m unittest discover -s frontend/tests -p test_replay_costs.py` 复核快照与旧版网页。

旧版网页与 CLI 共用 Python 金额格式化。网页将费用备注放在节点的「查看原因」，
并按出发顺序显示累计。快照保留网页原文，包括「另有1段未核实」中的空格规则。

## 已知取舍

### 地图用后端静态图拼接，不用高德 JS SDK

选点弹窗的地图是 `GET /places/map` 返回的 1024×768 静态图，前端按墨卡托公式自己拼帧
（`frontend/src/useStaticMap.js`）：拖动或缩放时，位移超出图幅 28px、或缩放级别差满 0.5 级，
才重新拉一张图（270ms 防抖）。

为什么不用高德 JS API：

- **前端零凭证**。项目所有 API Key 只存在后端 `.env`，浏览器不持有任何 provider 密钥。
  换 JS SDK 就要引入 `VITE_AMAP_JS_KEY`、安全密钥和域名白名单，等于在这条线上开口子。
- **回放模式会失效**。`PLAN_DATA_MODE=cache` 时前端需要在零外部请求下跑通完整流程
  （录制回放、三条验收样例）。浏览器没有 Key 就加载不了 SDK，地图选点会直接白屏；
  当前方案在回放模式下是显式降级，提示「地图选点需切换到实时数据」，不会静默失败。
- 换过去收益只有"交互手感"一项：原生地图拖动更顺。对一个地图属于辅助入口的项目，
  这个收益不值得上面两条代价。

代价如实记录：静态图换帧时会有一次重绘，移动端手感不如原生；`useStaticMap.js` 是命令式
DOM 操作包在 `useEffect` 里，不是纯 React 数据流。

**何时该换**：真上线且地图成为核心交互路径、或需要无后端纯前端部署、或移植维护成本超过
重写成本时，换 JS SDK 是正确选择——届时需要一并放弃"前端零凭证"这条约束。
