# HSNPhira V2 → PMP 插件迁移指南

## 概述

HSNPhira V2 是一个独立的 Python Flask 后端，为 HSNPhira 前端提供 Web API 和 SSE 房间事件流。现在它以 WASM 插件形式运行在 Phira-mp+ 上，无需独立部署、不需要 Python 运行时。

本文档说明从 HSNPhira V2 迁移到 `hsnphira-v2-pmp-plugin` 的核心变化。

## 架构变化

| 项目 | HSNPhira V2 | PMP 插件 |
|------|------------|----------|
| 运行方式 | 独立 Python 进程 | WASM 组件模型，运行在 PMP 进程内 |
| 依赖 | Python 3 + Flask + SQLite | 无额外依赖（PMP 提供运行环境） |
| 部署 | 单独启动/停止 | 复制 .wasm 到 plugins/ 目录即可 |
| HTTP 路由 | 通过 Flask 路由 | 通过 `http.register_route` 注册 |
| 鉴权 | 独立的 token/API key | 插件 HTTP/SSE 端点不使用旧 API token；访问控制由反向代理/网络层负责（详见第 5 节） |
| SSE 事件 | Flask SSE 端点 | PMP SSE Hub + 插件 `sse:translate` 回调 |
| 数据存储 | SQLite（phira_stats.db） | PostgreSQL（由 PMP 统一管理） |

## 快速迁移

### 1. 替换部署方式

**之前（HSNPhira V2）：**
```bash
# 需要 Python 环境
pip install flask
python api.py --port 5000
nginx 反向代理 /api/* → localhost:5000
```

**之后（PMP 插件）：**

当前 Release `v0.2.68` 的发布资产是 `.wasm` + `.capabilities.json`（旧 sidecar）；把两个文件放到 PMP 的 `plugins_dir`（systemd 标准安装：`/var/lib/pmpd/plugins`；用户级安装：`~/.local/share/pmpd/plugins`；以 `server_config.yml` 的 `plugins_dir` 为准），然后重启 `pmpd`：

```bash
sudo mkdir -p /var/lib/pmpd/plugins
# 从 GitHub Releases 下载 v0.2.68 的 .wasm 与 .capabilities.json 到该目录（文件名保持同一 stem：hsnphira-v2-pmp-plugin.*）
sudo systemctl restart pmpd
pmp exec "plugin list"
pmp exec "plugin info hsnphira-v2-pmp-plugin"
```

下一版本（`main` 已实现 manifest v2 内嵌，待 Release）起只需 `.wasm`；不支持内嵌 manifest 的旧 host（PMP 2.1.x / 2.0.x / 1.0.116）额外放同级 `.manifest.json`；PMP 1.0.115 及更早不支持 manifest v2，请升级。当前 Release 的资产与源码构建差异见 [README](../README.md) 的「发行版与部署」。

> 从 `main` 源码构建时，按下文「构建指引」用 `scripts/embed_manifest.py` 把 [`deploy/hsnphira-v2-pmp-plugin.manifest.json`](../deploy/hsnphira-v2-pmp-plugin.manifest.json) 内嵌进 `.wasm` 后再复制；`v0.2.68` 的发布资产尚未内嵌 manifest，需要保留 `.capabilities.json` sidecar。

### 2. API 端点变化

| 端点 | HSNPhira V2 | PMP 插件 | 变化 |
|------|------------|----------|------|
| 访客统计 | `/api/auth/visited/count` | `/api/auth/visited/count` | 无变化 |
| 房间列表（gooophira 兼容） | — | `/api/rooms` | **新增**（兼容 gooophira-mp `/api/rooms` 输出格式） |
| 房间列表 | `/api/rooms/info` | `/api/rooms/info` | 无变化 |
| 房间详情 | `/api/rooms/info/:name` | `/api/rooms/info/:name` | 无变化 |
| 房间事件流 | `/newapi/rooms/listen` | `/api/rooms/listen` | **路径变化** |
| 游玩排行 | `/rankapi/playtime_leaderboard` | `/rankapi/playtime_leaderboard` | 无变化 |

### 3. SSE 事件格式（映射后与 V2 契约一致）

PMP 的原始房间事件使用 snake_case 名称和 `room` / `user` / `data` / `record` / `round` 字段。插件在 `sse:translate` 中把它们映射为 V2 事件名与字段；SSE 的 `event:` 名称与 data 内的 `type` 保持一致。

| PMP 事件 | V2 事件 | V2 data | 说明 |
|----------|---------|---------|------|
| `create_room` | `RoomCreate` | `{"type":"RoomCreate","room_id":"test_room","data":{...}}` | 新房间 |
| `update_room` | `RoomModify` | `{"type":"RoomModify","room_id":"test_room","data":{...}}` | 房间数据更新 |
| `join_room` | `RoomJoin` | `{"type":"RoomJoin","room_id":"test_room","user_id":16}` | 用户加入房间 |
| `leave_room` | `RoomLeave` | `{"type":"RoomLeave","room_id":"test_room","user_id":16}` | 用户离开房间 |
| `player_score` | `RoomModify` | `{"type":"RoomModify","room_id":"test_room","data":{"record":{...}}}` | 实时成绩增量；V2 没有独立的单条成绩事件，不需要实时分数的客户端可忽略 `data.record` |
| `start_round` | `RoundComplete` | `{"type":"RoundComplete","room_id":"test_room"}` | 轮次切换（事件名沿用 V2 契约）；谱面与成绩明细通过 `/api/rooms/info` 获取 |

字段映射规则：

- `room` → `room_id`，`user` → `user_id`；
- `data` 原样放入 `data`；
- `player_score` 的 `record` 放入 `data.record`；
- `start_round` 的 `round` 详情不放入 `RoundComplete`，与 V2 事件格式保持一致。

未知事件按原样透传：`type` 保留服务端事件名，其余字段不变，便于后续扩展；前端应忽略不认识的 `type`。

#### 仅有的变化：SSE 端点路径

| 项目 | HSNPhira V2 | PMP 插件 |
|------|------------|----------|
| SSE 端点 | `/newapi/rooms/listen` | `/api/rooms/listen` |
| 事件体格式 | 同上 | 映射后一致 |
| 事件名 | `RoomCreate` / `RoomJoin` / `RoomLeave` / `RoomModify` / `RoundComplete` | 映射后一致 |
| 字段名 | `room_id`, `user_id` | 映射后一致 |
| `type` 字段 | 包含在 data 中 | 包含在 data 中 |

### 4. 访客统计（visited count）

HSNPhira V2 在 SQLite 中维护独立访客计数。PMP 由 PostgreSQL 统一管理：唯一访客数来自 `mp_users`，累计访问人次来自 `mp_user_visits`（每次连接自动记录）：

- `/api/auth/visited/count` → `{"visited_count": 1234}`（唯一访客，`COUNT(*) FROM mp_users`，host API `auth.unique_visitor_count`）
- `/api/auth/visitor/count` → `{"visitor_count": 5678}`（总访问人次，`COUNT(*) FROM mp_user_visits`，host API `auth.total_visit_count`）
- `/api/auth/visit/total` → `{"total_visits": 5678}`（同 `visitor/count`）

**数据迁移**：用户/游玩时长的完整导入步骤（含 `mp_users` 当前列与 `playtime` 表）见 [hsnphira-v2-migration.md](hsnphira-v2-migration.md)。要点：

- 旧 `user_playtime` 的时长应导入 PMP 的 **`playtime` 表**（`user_id, total_secs`），不是旧教程里的 `user_playtime` 表。
- 旧 `users` 导入 `mp_users` 时必填 `first_seen_at`/`last_seen_at`/`updated_at`（Unix 毫秒）；`name` 不能为空。
- 访问人次没有逐会话旧账本时无法精确回填，建议从新版本开始累计，不要伪造 `mp_user_visits` 行。
- 历史 SQLite 中的房间/轮次明细不应按旧 CSV→JSON 片段导入；PMP 2.x 使用 `mp_rounds`/`mp_round_results` 等表，详见迁移文档第 4 节。

### 4.1 跨域（CORS）

PMP 默认只允许同源请求。前端与 PMP HTTP 端口不同源时，在 `server_config.yml` 增加：

```yaml
cors_allow_origins: ["https://your-frontend.example"]
```

同源部署（nginx 将 `/api/*` 反代到 PMP）无需配置。

## 5. 鉴权变化

- **插件的 HTTP/SSE 端点**（`/api/*`、`/api/rooms/listen`）由 PMP 的插件 HTTP/SSE 机制暴露，插件代码本身不校验旧 HSNPhira 的 API token，也不使用 `RoomMonitorAuthenticate`。需要访问控制时请在反向代理/防火墙层限制（PMP 的 `http_port` 默认是内部端口，不应直接暴露公网）。
- **`RoomMonitorAuthenticate` 是 PMP 的游戏协议（二进制）命令，供房间监视器客户端使用，不是前端 SSE 的鉴权方式**。它的 `key` 是由 `HSN_SECRET_KEY` 派生的 `room_monitor` 共享密钥（`phira-mp-common::generate_secret_key("room_monitor", 64)`，类型为 `Vec<u8>`），不是明文 `"room_monitor:..."` 字符串。插件与 HSNPhira 前端都不需要发送该命令；如果你另有房间监视器接入 PMP，请参考 PMP 的协议/密钥派生实现。
- 旧 HSNPhira V2 的独立 API token / `HSN_SECRET_KEY` 校验逻辑不再由本插件承接；从旧后端迁移到插件后，前端只需把 SSE 端点改为 `/api/rooms/listen`（见下节）。

### 6. 前端适配

如果前端原本按 V2 事件契约（`RoomCreate` 等）处理，只需更新 SSE 端点 URL：

```javascript
// 之前（HSNPhira V2 Python 后端）
const source = new EventSource("/newapi/rooms/listen");

// 之后（PMP 插件）
const source = new EventSource("/api/rooms/listen");
```

如果现有前端是按旧版插件透传的 snake_case 事件名写的，请按第 3 节的事件表调整。

## 构建指引

从源码构建插件的 .wasm 文件：

```bash
# 1. 安装 Rust + WASM 目标
rustup target add wasm32-unknown-unknown
cargo install wasm-tools

# 2. 在仓库根目录构建
# Cargo 会按 plugin/Cargo.toml 固定的 tag 获取 phira-plugin-sdk；
# wit/phira-plugin.wit 是同一 tag 的同步副本，无需额外下载。
cargo build -p hsnphira-v2-pmp-plugin --target wasm32-unknown-unknown --release
wasm-tools component new \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.wasm \
  -o target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm

# 3. 将 manifest v2 内嵌为 wasm 顶层的 pmp-manifest custom section
#    （发布工作流同样执行此步骤；仅需 Python 3 标准库）
python3 scripts/embed_manifest.py \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
  deploy/hsnphira-v2-pmp-plugin.manifest.json \
  --cargo-toml plugin/Cargo.toml
python3 scripts/embed_manifest.py --check \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
  deploy/hsnphira-v2-pmp-plugin.manifest.json
```

## 常见问题

### SSE 事件不显示

如果前端收到空的 SSE 事件（`event:\ndata: {}`），说明插件版本与服务器不匹配。请确保：

1. 插件 WASM 已更新到当前 Release 的版本（且 `.wasm` 与所需的 `.capabilities.json` / `.manifest.json` 同名基）
2. 服务器 PMP 版本满足兼容性要求：≥ 1.0.116（支持 manifest v2；推荐当前稳定版 2.2.x）；1.0.115 及更早不支持 manifest v2

旧版插件直接透传服务端的 snake_case 事件名。当前版本在 `sse:translate` 中映射为 `RoomCreate` / `RoomModify` / `RoomJoin` / `RoomLeave` / `RoundComplete`，并统一使用 `room_id` / `user_id` 字段。如果前端仍收到 snake_case 事件，说明加载的是旧版 `.wasm`。

### SSE / API 访问失败

1. 先确认插件已加载：`pmp exec "plugin list"`，并查看 `pmpd` 日志中的插件加载/能力错误。
2. 确认前端访问的是 PMP 的 HTTP 端口（默认 `12347`，经反向代理）且与前端同源，或已在 `server_config.yml` 配置 `cors_allow_origins`。
3. 插件端点不使用旧 HSNPhira 的 API token，也不需要 `RoomMonitorAuthenticate`；若通过公网访问，请在反向代理层加访问控制（不要直接暴露 `http_port`）。

### 数据不兼容

HSNPhira V2 的 SQLite 数据（用户、游玩时间排行等）不会自动迁移到 PMP 的 PostgreSQL。参考 [hsnphira-v2-migration.md](hsnphira-v2-migration.md) 进行数据迁移（注意 `playtime` 表与 `mp_users` 当前列，不要照搬旧版 SQL）。
