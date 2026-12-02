# Media Fetch — Web UI

Telegram Media Downloader 的 React 前端（替代原 Layui 界面）。

## 技术栈

- Vite 8 + React 19 + TypeScript
- 原生 CSS（设计令牌 + 组件样式，无 UI 框架依赖）
- 深色 / 浅色双主题（`data-theme` + CSS 变量）

## 开发

```bash
cd webui
npm install
npm run dev          # http://localhost:5199/app/
```

开发服务器已配置代理，把 `/get_*`、`/set_download_state`、`/login` 等接口转发到 Flask（默认 `http://127.0.0.1:5000`）。请先启动后端：

```bash
# 项目根目录
python media_downloader.py     # 或使用 tools/web_dev_harness.py 做纯 Web 联调
```

## 构建

```bash
npm run build
```

产物输出到 `../module/static/app/`，由 Flask 在 `/app/` 路由托管。启动后端后访问 `http://<host>:<port>/app/`，根路径 `/` 会自动跳转过去。

## 目录结构

```
src/
  api/          # 接口客户端与类型定义
  components/   # 外壳、图标、徽章等公共组件
  pages/        # 进行中 / 任务结果 / 整理计划 / 频道订阅 / 实时日志 / 系统设置 / 登录
  lib/          # 主题、格式化工具
  styles/       # tokens.css（设计变量）+ global.css（组件样式）
```

## 与后端的约定

- 页面入口：`/app/`（Flask `react_app` 路由，history 模式回退到 index.html）
- 认证：`/auth_status` 探测登录态；`POST /login` 接收 AES 加密密码；`/logout` 退出
- 数据接口沿用原有 Flask 路由，未改动返回结构
