# Person Evoke · 小米手环 9 Pro 个人管理平台

## 架构与目录结构

[数据架构与接入规范](DATA_ARCHITECTURE.md) 列出 `POST /api/ingest` 的 12 种命令、事务边界、去重规则和统计口径。旧采集接口已移除。

- **`host_ble_bridge/`**：宿主机（Mac）极简可审计 BLE 代理（仅依赖 `bleak<1.0`，绑定 `127.0.0.1:18923`，校验随机 `BRIDGE_TOKEN`），拆分为：
  - [`ble_bridge.py`](host_ble_bridge/ble_bridge.py)：HTTP 服务入口与请求路由。
  - [`ble_manager.py`](host_ble_bridge/ble_manager.py)：`SharedBlePool` 与 `BleSession` 连接池管理。
  - [`macos_host.py`](host_ble_bridge/macos_host.py)：macOS 宿主上下文采集（当前应用、路由器 MAC、闲置时间等）。
- **`host_apple_reader/`**：可选的只读 macOS 辅助工具（Swift 编译为 `PersonEvokeReader.app`），用于读取本机专注模式与 Biome 远端应用上下文。
- **`docker_agent/`**：Docker 容器（`person-evoke:latest`，非 root 用户 `appuser`），模块化包结构如下：
  - **`evoke/`**：核心应用包（`config.py`、`db.py`、`state.py`、`bridge_client.py`、`app.py`、`cli.py`、`mcp_server.py`），以及按职责拆分的子包：`miwear/`（MiWear BLE V2 加密与协议栈）、`schemas/`（Pydantic 请求模型）、`services/`（领域服务与 `APScheduler` 调度器）、`routers/`（FastAPI 分域路由）。根目录 `web_app.py`、`cli.py`、`mcp_server.py`、`bridge_client.py`、`miwear_v2.py` 保留兼容入口。
  - **`static/`**：零构建模块化前端（`index.html`、`css/{tokens,layout,components}.css`、`js/{store,api,charts,sse,main}.js`、`js/views/*.js`），集成构建时预置的 `Chart.js` v4（本地 SVG 回退）。
  - **`tests/`**：基于 `pytest` + `TestClient` 的隔离单元测试与 API 集成测试。
  - **开源技术栈替换**：使用 `pydantic-settings`、`httpx`、`icalendar`（RFC 5545 解析）、`apscheduler`（`AsyncIOScheduler`）、`sse-starlette`、`typer`、`Chart.js`、`pytest` 替代原有手写实现。
  - 另包含用于提取小米手环密钥的 [`Dockerfile.token_extractor`](docker_agent/Dockerfile.token_extractor)。
- **`band_rpk/`**：小米手环 Vela 小程序（`.rpk`）源码与打包脚本 [`build_rpk.sh`](band_rpk/build_rpk.sh)。
- **`docker-compose.yml`**：可选的 Compose 编排文件（对应 `start.sh` 中的容器运行参数）。
- **`.env.example`**：敏感凭据与运行时环境变量模板（实际配置保存在本地 `.env`，已加入 `.gitignore`）。

---

## 环境初始化与配置

### 1. 创建本地配置文件
```bash
cp .env.example .env
chmod 600 .env
```
在 `.env` 中填入：
- `BAND_UUID`：手环在 macOS CoreBluetooth 下的设备 UUID
- `BAND_AUTH_KEY`：32 位十六进制手环 Auth Key
- 可选变量（`WEB_PORT`、`BRIDGE_PORT`、`TZ`、`LLM_API_KEY` 等）见 [`.env.example`](.env.example)。

### 2. 提取手环 Auth Key（可选，使用 `Dockerfile.token_extractor`）
若尚未获取 `BAND_AUTH_KEY`，可使用内置的容器化提取工具（基于 `Xiaomi-cloud-tokens-extractor`）从小米云获取：
```bash
docker build -f docker_agent/Dockerfile.token_extractor -t mi-token-extractor docker_agent
docker run --rm -it mi-token-extractor
```
按提示登录小米账号并选择对应区域后，在输出中找到手环设备的 `Token / Auth Key` 填入 `.env` 的 `BAND_AUTH_KEY`。

### 3. 构建宿主机 BLE Bridge 虚拟环境与主容器镜像
```bash
python3 -m venv host_ble_bridge/.venv
host_ble_bridge/.venv/bin/pip install -r host_ble_bridge/requirements.txt

docker build -t person-evoke:latest docker_agent
```

### 4. 扫描手环 `BAND_UUID`（如未知）
先启动一次桥接或使用 `./start.sh` 后运行：
```bash
TOKEN="$(cat .bridge_token)"
docker run --rm --add-host=host.docker.internal:host-gateway \
  -e BRIDGE_TOKEN="$TOKEN" person-evoke:latest scan
```

### 5. 可选组件编译
- **编译手环 Vela 小程序（`.rpk`）**：
  ```bash
  ./band_rpk/build_rpk.sh
  ```
  产物输出到 `data/rpk/person-evoke-band.rpk`（调试签名证书保存在本地 `band_rpk/sign/`，不纳入 Git 版本控制）。
- **编译 macOS 只读辅助 App（`PersonEvokeReader.app`）**：
  ```bash
  ./host_apple_reader/build.sh
  ```

---

## 一键启动 / 停止 Web 管理平台
```bash
./start.sh
```
启动后在浏览器打开：**http://127.0.0.1:18765**（可在 `.env` 中设置 `WEB_PORT` 或执行 `WEB_PORT=19000 ./start.sh`）。

停止服务：
```bash
./stop.sh
```

也可以仅通过 Docker Compose 管理 Web 容器（宿主机仍需先由 `./start.sh` 启动 `host_ble_bridge`）：
```bash
docker compose up -d --build
```

---

## 测试与自检
在容器内运行完整 `pytest` 单元测试与 API 测试（测试使用独立临时数据库，不会修改 `data/evoke.db`）：
```bash
docker run --rm --entrypoint pytest person-evoke:latest -v tests/
docker run --rm --entrypoint python3 person-evoke:latest -m evoke.miwear.selftest
```

---

## Web 平台核心功能
1. **总览与即时控制**：实时读取手环电量/充电状态/固件、今日步数与心率、震动找手环、即时推送通知。
2. **手环闹钟 & 批量导入**：同步手环原生闹钟（启停/删除/新增），支持 `HH:MM 标签 | 周期`、CSV、JSON 批量解析预览与一键写入，内置 3 套日程模板。
3. **久坐提醒**：直接读取并写入手环原生久坐提醒开关、有效时段、午休免打扰时段与拉伸引导。
4. **每日日程提醒（调度中心）**：支持不限数量的每日定时提醒（喝水、护眼、复盘等），到点自动推送到手环；并提供一键复制的 **MCP Server** 配置。

---

## 命令行示例
```bash
TOKEN="$(cat .bridge_token)"

docker run --rm --add-host=host.docker.internal:host-gateway --env-file .env \
  -e BRIDGE_TOKEN="$TOKEN" person-evoke:latest alarms

docker run --rm --add-host=host.docker.internal:host-gateway --env-file .env \
  -e BRIDGE_TOKEN="$TOKEN" person-evoke:latest sedentary
```
