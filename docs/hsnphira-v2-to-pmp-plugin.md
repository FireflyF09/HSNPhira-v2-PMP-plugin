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
| 鉴权 | 独立的 token/API key | 使用 PMP 的 Shared Key 鉴权（HSN_SECRET_KEY） |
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
```bash
# 只需要一个 .wasm 文件（能力声明已内嵌在 manifest v2 中）
mkdir -p plugins
cp hsnphira_v2_pmp_plugin.component.wasm plugins/hsnphira-v2-pmp-plugin.wasm
# 仅未支持内嵌 manifest 的 host 需要（如 2.1.x / 2.0.x / 1.0.116）；2.2.0+ 已内嵌 manifest，可跳过
cp deploy/hsnphira-v2-pmp-plugin.manifest.json plugins/
# 重启 PMP 即生效
systemctl restart phira-mp-plus
# PMP 自动管理 /api/* 路由
```

> `hsnphira_v2_pmp_plugin.component.wasm` 需按下方「构建指引」内嵌 manifest v2 后再复制。能力声明（`state.read`、`http`）内联在 [`deploy/hsnphira-v2-pmp-plugin.manifest.json`](../deploy/hsnphira-v2-pmp-plugin.manifest.json) 中；旧的 `capabilities.json` sidecar 已移除，不再需要单独复制。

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

HSNPhira V2 在 SQLite 中维护独立访客计数。PMP 由 `mp_users` 表统一管理（每次用户连接自动记录），通过 `SELECT COUNT(*) FROM mp_users` 查询累计独立访客数。

**数据迁移（从 SQLite 到 PostgreSQL）：**

```bash
# visited_count = SELECT COUNT(*) FROM mp_users，由 PMP 自动维护
# 首次部署后从 0 开始，用户连接时自动写入 mp_users
# 如需迁移旧数据，直接 INSERT 到 mp_users 表：
sqlite3 phira_stats.db "
  SELECT DISTINCT user_id, 'migrated', 'zh-CN', '', 0, 0, 0, 0
  FROM user_playtime
" | psql -d phira_mp_plus -c "
  CREATE TEMP TABLE tmp_users (user_id INT, name TEXT, lang TEXT, ip TEXT, first BIGINT, last BIGINT, conn BIGINT, updated BIGINT);
  \copy tmp_users FROM STDIN WITH CSV;
  INSERT INTO mp_users (user_id, name, language, ip, first_seen_at, last_seen_at, last_connected_at, updated_at)
  SELECT user_id, name, lang, ip, first, last, conn, updated FROM tmp_users
  ON CONFLICT (user_id) DO NOTHING;
"
```

访问端点返回 JSON（错误时带 `http_status`，由宿主映射为真实状态码）：

- `/api/auth/visited/count` → `{"visited_count": 1234}`（唯一访客，`mp_users` 行数）
- `/api/auth/visitor/count` → `{"visitor_count": 5678}`（总访问人次，`mp_user_visits` 行数）
- `/api/auth/visit/total` → `{"total_visits": 5678}`

### 4.1 跨域（CORS）

PMP 默认只允许同源请求。前端与 PMP HTTP 端口不同源时，在 `server_config.yml` 增加：

```yaml
cors_allow_origins: ["https://your-frontend.example"]
```

同源部署（nginx 将 `/api/*` 反代到 PMP）无需配置。

## 5. 鉴权变化

HSNPhira V2 使用独立的 API token 鉴权。PMP 插件使用 PMP 的 Shared Key 鉴权机制：

```bash
# 在 PMP 配置中设置共享密钥
# 该密钥会与 "room_monitor" 组合生成鉴权令牌
export HSN_SECRET_KEY="your-secret-key"
```

前端连接 SSE 时通过 `RoomMonitorAuthenticate` 命令验证：

```json
{
  "command": "RoomMonitorAuthenticate",
  "key": "room_monitor:..."  // 由 HSN_SECRET_KEY 派生
}
```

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

1. 插件 WASM 已更新到最新版本
2. 服务器 PMP 版本 ≥ 0.5.1650

旧版插件直接透传服务端的 snake_case 事件名。当前版本在 `sse:translate` 中映射为 `RoomCreate` / `RoomModify` / `RoomJoin` / `RoomLeave` / `RoundComplete`，并统一使用 `room_id` / `user_id` 字段。如果前端仍收到 snake_case 事件，说明加载的是旧版 `.wasm`。

### 鉴权失败

PMP 的 RoomMonitorAuthenticate 使用基于 HSN_SECRET_KEY 的共享密钥。确保：

1. 服务器配置了 `HSN_SECRET_KEY` 环境变量
2. 前端使用正确的密钥生成鉴权令牌

### 数据不兼容

HSNPhira V2 的 SQLite 数据（如游玩时间排行）不会自动迁移到 PMP 的 PostgreSQL。参考 [hsnphira-v2-migration.md](hsnphira-v2-migration.md) 进行数据迁移。
