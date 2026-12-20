# HSNPhira v2 数据迁移教程

本文档说明如何把旧 HSNPhira v2 后端（Python 分支 `backend-extension` / `backend-remake`，SQLite `phira_stats.db`）中的**用户与游玩时长**迁移到 Phira-mp+（PMP）的 PostgreSQL 数据库。

> 适用版本：PMP 2.x（当前稳定 `v2.2.x`）。PMP 2.x 以 PostgreSQL 为唯一持久化权威；旧文档里的 `phira_mp` 库名、`user_playtime` 表、`data/rounds/` JSON 文件方案已不适用，本页按当前 schema 修正。
>
> 迁移前请备份旧 SQLite 与 PMP 数据库，并先在测试环境验证。表结构以 PMP 仓库 `phira-mp-plus-server/migrations/` 为准（本页对应 `playtime`、`mp_users`、`mp_user_visits`、`mp_round_results` 等表）。
>
> 本页只覆盖能核对的两类数据：**游玩时长**与**用户**。访客/房间历史/轮次明细见文末说明——没有等价的一键导入脚本，不建议照搬旧教程的 CSV→JSON 片段。

## 迁移来源

| 分支 | 语言 | 数据存储 | 说明 |
|------|------|---------|------|
| `backend-extension` | Python (Flask) | SQLite (`phira_stats.db`) | 排行/谱面/用户统计等扩展 API |
| `backend-remake` | Python | SQLite/PostgreSQL | 完整后端（含 phira-mp 兼容层） |

## 0. 前置条件

- PMP 已按[部署文档](https://github.com/HyperSynapseNetwork/Phira-mp-plus/blob/main/docs/deployment.md)启动并完成数据库迁移；默认库名为 `phira_mp_plus`（以 `server_config.yml` / `PM_DATABASE_URL` 为准）。
- 本机有 `sqlite3` 与 `psql`，并能连接 PMP 使用的 PostgreSQL。
- PMP 中的用户 ID 即 Phira 用户 ID；PMP 的 `mp_users` 不保存旧后端的 `phira_id` 列，迁移前请把旧数据转换为 Phira `user_id`。

## 1. 用户数据（`mp_users`）

PMP 的 `mp_users` 列（见 `20260721000001_initial_schema.sql` 与 `20260729000001_add_login_count.sql`）：

```text
user_id (PK), name (NOT NULL), language (default ''), ip (nullable),
first_seen_at (NOT NULL, Unix ms), last_seen_at (NOT NULL, Unix ms),
last_connected_at (nullable), last_disconnected_at (nullable),
updated_at (NOT NULL, Unix ms), login_count (default 0)
```

旧库的 `users` 表列名可能不同，请先确认再导出（下面按 `user_id`、`name` 两列举例；没有昵称时用 `migrated-<id>` 兜底）：

```bash
# 1) 从旧 SQLite 导出 user_id,name 为 CSV（按旧库实际列名调整 SELECT）
sqlite3 -csv phira_stats.db \
  "SELECT user_id, COALESCE(name, 'migrated-' || user_id) FROM users;" > users_export.csv

# 2) 导入 PMP（时间戳用当前毫秒；已存在的 user_id 不覆盖）
psql -d phira_mp_plus <<'SQL'
CREATE TEMP TABLE tmp_users (user_id INT, name TEXT);
\copy tmp_users FROM 'users_export.csv' WITH (FORMAT csv)
INSERT INTO mp_users (user_id, name, language, first_seen_at, last_seen_at, updated_at)
SELECT user_id,
       name,
       '',
       (EXTRACT(EPOCH FROM now()) * 1000)::BIGINT,
       (EXTRACT(EPOCH FROM now()) * 1000)::BIGINT,
       (EXTRACT(EPOCH FROM now()) * 1000)::BIGINT
FROM tmp_users
ON CONFLICT (user_id) DO NOTHING;
SQL
```

> 若旧库只有 `user_playtime` 而没有用户表：可在导出 SQL 里按 `user_id` 去重并生成兜底昵称（`'migrated-' || user_id`）；昵称之后可让用户重新登录或由管理端修正。

## 2. 游玩时长（`playtime`）

PMP 的游玩排行读取 `playtime` 表（`user_id`、`total_secs`、`session_start`、`server_instance_id`、`session_id`）并左连接 `mp_users` 取昵称；**不再有 `user_playtime` 表**。

```bash
# 1) 导出：旧表的时长列名/单位请先确认；若为毫秒先 /1000 换成秒
sqlite3 -csv phira_stats.db \
  "SELECT user_id, COALESCE(SUM(play_duration), 0) FROM user_playtime GROUP BY user_id;" > playtime_export.csv

# 2) 导入 PMP（已存在则更新 total_secs；session_start 保持 NULL 表示当前无进行中会话）
psql -d phira_mp_plus <<'SQL'
CREATE TEMP TABLE tmp_playtime (user_id INT, total_secs BIGINT);
\copy tmp_playtime FROM 'playtime_export.csv' WITH (FORMAT csv)
INSERT INTO playtime (user_id, total_secs)
SELECT user_id, GREATEST(total_secs, 0) FROM tmp_playtime
ON CONFLICT (user_id) DO UPDATE SET total_secs = EXCLUDED.total_secs;
SQL
```

若旧 `user_playtime` 的列名为 `play_duration`/`duration` 等不一致，按实际列名改 SELECT；如果同时导入了用户表，排行昵称会自动从 `mp_users.name` 取到。

## 3. 访客/访问计数

- `/api/auth/visited/count` → `COUNT(*) FROM mp_users`（唯一访客人数）；导入用户后即计入，新用户首次连接也会自动写入 `mp_users`。
- `/api/auth/visitor/count` 与 `/api/auth/visit/total` → `COUNT(*) FROM mp_user_visits`（总访问人次，同一用户多次登录累加）。`mp_user_visits` 是带 `event_id` 唯一键的会话级账本（`event_id, session_id, user_id, connected_at, created_at`）；旧后端的“累计访问人次”若没有逐会话记录，**无法精确回填**。
- 建议：只迁移用户与游玩时长，访问人次从新版本开始累计；不要伪造 `mp_user_visits` 行（会与 PMP 的 `login_count` 对账、幂等键冲突）。

## 4. 房间历史与轮次数据

PMP 2.x 把房间历史与轮次写入 PostgreSQL：`mp_user_room_history`、`mp_rounds`、`mp_round_results`、`mp_round_player_data`、`mp_round_touch_batches` / `mp_round_judge_batches` 等；不再使用旧文档里的 `data/rounds/<uuid>` JSON 文件或 `round_store`。旧 `backend-remake` 的 `round_results` CSV 与当前 schema 没有一一对应关系（需要 `round_uuid`、`room_id`、`user_id`、`score`、`accuracy`、`payload` 与毫秒时间戳）；本文不提供未经验证的批量转换脚本。

- 旧轮次数据建议仅归档保留，不强行导入；新轮次会自动持久化。
- 若确实需要保留某段历史成绩，请按 `mp_round_results` 的列定义写一次性导入脚本，并在测试库验证后再执行。

## 5. 从 `backend-remake` 迁移完整服务

`backend-remake` 分支包含以下组件，对应到当前项目：

| backend-remake 组件 | 当前替代 |
|---------------------|----------|
| `phira/`（Phira API 代理） | PMP 的 `phira_client.rs` + `PhiraRetryClient` |
| `phira-mp/`（游戏服务端） | `phira-mp-plus-server`（PMP） |
| `phira-web-monitor/`（Web 监控） | PMP HTTP `GET /api/events` SSE + `GET /api/ws` WebSocket；或 Phira+ Frontend（PPF）的 WASM 查看器 |
| `phira-mp-logprocessor/`（日志处理） | PMP 内置遥测/事件持久化与保留清理（`mp_runtime_telemetry_*` 等） |
| HSNPhira 扩展 Web API（访客/房间/排行/SSE） | 本插件 `hsnphira-v2-pmp-plugin`（运行在 PMP 内） |

## 参考

- [HSNPhira backend-extension 分支](https://github.com/HyperSynapseNetwork/HSNPhira/tree/backend-extension)
- [HSNPhira backend-remake 分支](https://github.com/HyperSynapseNetwork/HSNPhira/tree/backend-remake)
- [Phira-mp+ WIT 插件 SDK](https://github.com/HyperSynapseNetwork/Phira-mp-plus/tree/v1.0.115/phira-plugin-sdk)
- [Phira-mp+ 部署与数据库配置](https://github.com/HyperSynapseNetwork/Phira-mp-plus/blob/main/docs/deployment.md)

> 迁移脚本仅为示例，执行前务必在测试库验证；PMP 的 schema 以 `phira-mp-plus-server/migrations/` 为准。
