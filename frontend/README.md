# React + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the Oxlint configuration

If you are developing a production application, we recommend using TypeScript with type-aware lint rules enabled. Check out the [TS template](https://github.com/vitejs/vite/tree/main/packages/create-vite/template-react-ts) for information on how to integrate TypeScript and Oxlint's TypeScript related rules in your project.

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
