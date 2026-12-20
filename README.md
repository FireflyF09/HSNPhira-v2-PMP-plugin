# HSNPhira v2 Web API Plugin for Phira-mp+

HSNPhira v2 前端所需的 Web API 端点，以 WASM 插件形式运行在 Phira-mp+（PMP）上。

## 功能

提供 HSNPhira v2 前端所需的 REST API 端点：

- **访客统计** — 唯一访客数量（`mp_users`）和累计访问人次（`mp_user_visits`）
- **房间 API** — 房间列表、详情
- **游玩时间排行** — 在线时长排行（PMP `playtime` 表）
- **房间事件流** — SSE 实时房间事件（`/api/rooms/listen`）

## 发行版与部署

> 本文档随 `main` 更新；**部署时以 Releases 页面的实际资产为准**。当前最新 Release 为 **`v0.2.68`**，它尚未包含 manifest v2 内嵌（该改动已在 `main`，将在下一版本发布）。

### 当前 Release `v0.2.68`（推荐）

`v0.2.68` 的发布资产为两个文件，必须放在**同一插件目录、同一文件名基**：

- `hsnphira-v2-pmp-plugin.wasm`
- `hsnphira-v2-pmp-plugin.capabilities.json`（旧版 sidecar，声明 `state.read` + `http`）

PMP 2.x 读取插件能力声明的顺序是：wasm 内嵌 `pmp-manifest` → 同级 `<stem>.manifest.json` → 旧 `<stem>.capabilities.json` → 默认非特权能力；因此 `v0.2.68` 在 PMP 2.x 上通过旧 sidecar 兼容读取。插件目录默认是 `plugins`（相对 `WorkingDirectory`）：

- systemd 标准安装：`/var/lib/pmpd/plugins`（`install.sh` 的 `DATA_DIR=/var/lib/pmpd`）
- 用户级安装：`~/.local/share/pmpd/plugins`
- 自定义安装：以 `server_config.yml` 的 `plugins_dir` 为准

```bash
# 1. 创建插件目录（按实际安装方式调整路径）
sudo mkdir -p /var/lib/pmpd/plugins

# 2. 下载当前 Release 的两个资产
sudo wget -O /var/lib/pmpd/plugins/hsnphira-v2-pmp-plugin.wasm \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/download/v0.2.68/hsnphira-v2-pmp-plugin.wasm
sudo wget -O /var/lib/pmpd/plugins/hsnphira-v2-pmp-plugin.capabilities.json \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/download/v0.2.68/hsnphira-v2-pmp-plugin.capabilities.json

# 3. 重启 PMP 守护进程（PMP 2.x 的 systemd 服务名是 pmpd）
sudo systemctl restart pmpd

# 4. 验证（管理命令通过 pmp 客户端经 OpenUDS 执行）
pmp exec "plugin list"
pmp exec "plugin info hsnphira-v2-pmp-plugin"
curl -fsS http://127.0.0.1:12347/api/rooms/info
```

> `releases/latest/download/...` 也可用，但会随最新 Release 漂移；固定版本号更可复现。若插件未加载，先看 `pmpd` 日志与 `plugins_dir`，并确认两个文件同名基（`hsnphira-v2-pmp-plugin.*`）。

### 下一版本（`main` 已实现，待发布）

`main` 已改为 manifest v2 内嵌（`pmp-manifest` custom section），并移除旧的 `capabilities.json` 发布资产：

- **PMP ≥ 2.2.0**：只需下载 `.wasm`（下一版本 Release 的 `.wasm` 已内嵌 manifest）。
- **不支持内嵌 manifest、但支持 manifest v2 的 host**（PMP 2.1.x、2.0.x、1.0.116）：额外下载同名 `hsnphira-v2-pmp-plugin.manifest.json` 放在同级目录作为回退。
- **PMP 1.0.115 及更早**：不支持 manifest v2，请升级（推荐当前稳定版 2.2.x）。
- 在下一版本 Release 发布前，请按上面的 `v0.2.68` 步骤部署；Release 发布后本节的资产说明会随实际发布内容更新。

## 能力声明（manifest v2）

插件能力在 `main` 上统一声明在 [`deploy/hsnphira-v2-pmp-plugin.manifest.json`](deploy/hsnphira-v2-pmp-plugin.manifest.json)（manifest v2，与 PMP 的 `<stem>.manifest.json` 同格式）：

- `schema_version` 为 `2`，`name` 为稳定插件 ID `hsnphira-v2-pmp-plugin`，`version` 与 `plugin/Cargo.toml` 保持一致（`Bump Version` 工作流会同步更新两处），`api_version` 为 `3`。
- 当前声明能力：`state.read`、`http`（`http` 为敏感能力，必须显式声明）。
- `main` 的发布与本地构建会由 [`scripts/embed_manifest.py`](scripts/embed_manifest.py) 把同一份 JSON 作为 WASM 顶层 custom section `pmp-manifest` 内嵌进 `.wasm`：幂等（相同 manifest 不重复追加），已存在不同/重复 section 时会清理并替换为唯一一份；`--check` 校验已嵌入内容，`--validate` 可单独校验 manifest 与 `Cargo.toml` 版本一致，`--expect-version` 用于 release 工作流校验 manifest 版本等于发布版本。脚本仅依赖 Python 3 标准库，并带有伪造 WASM 字节的自测 [`scripts/test_embed_manifest.py`](scripts/test_embed_manifest.py)。
- host 能力声明读取顺序：内嵌 `pmp-manifest` → 同级 `<stem>.manifest.json` → 旧 `<stem>.capabilities.json` → 默认授予。未知能力会被拒绝加载；格式错误的声明不会静默回退。
- **当前 Release `v0.2.68` 例外**：它的发布资产仍是 `hsnphira-v2-pmp-plugin.capabilities.json`（旧 sidecar），未内嵌 manifest；`main` 上的“只下载 `.wasm`”流程要等下一版本 Release 后才适用。

## 从源码构建

### 安装 Rust

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
```

### 安装 WASM 目标

```bash
rustup target add wasm32-unknown-unknown
```

### 验证环境

```bash
rustc --version                    # 需 1.75+
rustup target list --installed     # 需包含 wasm32-unknown-unknown
cargo --version
```

## 构建

### 1. 克隆插件仓库

```bash
git clone https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin
cd HSNPhira-v2-PMP-plugin
```

### 2. 准备 SDK 与 WIT

Cargo 会按 `plugin/Cargo.toml` 中固定的 tag（`v1.0.115`）自动获取 `phira-plugin-sdk`（WIT ABI `0.3.0`）。仓库内的 `wit/phira-plugin.wit` 是同一 tag 的同步副本，无需额外下载或建软链；升级 SDK tag 时需同时更新该文件（CI 会校验两者一致）。

### 3. 安装 wasm-tools

```bash
cargo install wasm-tools
```

### 4. 编译并内嵌 manifest（在仓库根目录执行）

```bash
rustup target add wasm32-unknown-unknown
cargo build -p hsnphira-v2-pmp-plugin --target wasm32-unknown-unknown --release
wasm-tools component new \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.wasm \
  -o target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm

# 将 manifest v2 作为 pmp-manifest custom section 内嵌进 wasm（仅需 Python 3 标准库）
python3 scripts/embed_manifest.py \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
  deploy/hsnphira-v2-pmp-plugin.manifest.json \
  --cargo-toml plugin/Cargo.toml
python3 scripts/embed_manifest.py --check \
  target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
  deploy/hsnphira-v2-pmp-plugin.manifest.json
```

产物：`target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm`（工作区共享根目录 `target/`，已内嵌 manifest v2）。`--cargo-toml` 会校验 manifest 的 `name`/`version` 与 `plugin/Cargo.toml` 一致；手动修改版本时请同时更新 `deploy/hsnphira-v2-pmp-plugin.manifest.json`。

契约映射单测不依赖 WASM 运行时：

```bash
cargo test -p hsnphira-v2-contract
```

### 5. 查看编译产物

```bash
ls -lh target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm
```

### 6. 清理构建

```bash
cargo clean
```

## 部署

> 前端与 PMP HTTP 不同源时，需要在 PMP 的 `server_config.yml` 配置 `cors_allow_origins`（例如 `["https://your-frontend.example"]`）；同源部署（Nginx 把 `/api/*` 反代到 PMP）无需配置。

### 1. 从 Release 下载（推荐）

见上文「发行版与部署」：当前 `v0.2.68` 需要 `.wasm` + `.capabilities.json`；下一版本 Release 起只需 `.wasm`（旧 host 另需 `.manifest.json`）。

### 2. 或从本地构建复制

```bash
# 按上文「构建」步骤编译后，组件产物已内嵌 manifest v2
cp target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
   /var/lib/pmpd/plugins/hsnphira-v2-pmp-plugin.wasm

# 仅不支持内嵌 manifest 的 host 需要（PMP 2.1.x / 2.0.x / 1.0.116）；2.2.0+ 已内嵌，可跳过
cp deploy/hsnphira-v2-pmp-plugin.manifest.json \
   /var/lib/pmpd/plugins/hsnphira-v2-pmp-plugin.manifest.json
```

### 3. 验证

```bash
pmp exec "plugin list"                          # 检查已加载
pmp exec "plugin info hsnphira-v2-pmp-plugin"   # 查看详情
curl -fsS http://127.0.0.1:12347/api/rooms/info # HTTP 验证
```

## API 端点

| 路由 | 方法 | 用途 |
|------|------|------|
| `/api/auth/visited/count` | GET | 唯一访客数量（`COUNT(*) FROM mp_users`，host API `auth.unique_visitor_count`） |
| `/api/auth/visitor/count` | GET | 总访问人次（`COUNT(*) FROM mp_user_visits`，host API `auth.total_visit_count`） |
| `/api/auth/visit/total` | GET | 总访问人次（同 `visitor/count`，全称） |
| `/api/rooms` | GET | 房间列表（gooophira-mp 兼容格式） |
| `/api/rooms/info` | GET | 房间列表 |
| `/api/rooms/info/:name` | GET | 单房间详情 |
| `/api/rooms/listen` | SSE | 房间事件流（映射为 HSNPhira v2 事件契约） |
| `/rankapi/playtime_leaderboard` | GET | 游玩时间排行榜（`playtime` 表 + `mp_users`） |

事件映射、鉴权与旧后端差异见 [`docs/hsnphira-v2-to-pmp-plugin.md`](docs/hsnphira-v2-to-pmp-plugin.md)；历史数据迁移见 [`docs/hsnphira-v2-migration.md`](docs/hsnphira-v2-migration.md)。

## 兼容性

- **PMP**：最低 `1.0.116`（支持 manifest v2）；推荐当前稳定版 `2.2.x`。`1.0.115` 及更早不支持 manifest v2，请升级。
- **插件与 PMP 的版本关系**：插件构建固定 SDK/WIT tag `v1.0.115`（WIT ABI `0.3.0`），与 PMP 2.2.x 的 WIT 定义一致；插件按 Release 独立发布，不随 PMP 版本号变化。
- 需要 PMP 提供的能力：`state.read`（`auth.unique_visitor_count`、`auth.total_visit_count`、`playtime.leaderboard`、`rooms.*` 等）与 `http`（注册 HTTP 路由与 SSE）；这些宿主接口在 PMP 2.2.x 已核实存在。

## 常见问题

### WIT 文件找不到

```
failed to read path for WIT ../wit/phira-plugin.wit
```

解决：确认仓库内的 `wit/phira-plugin.wit` 存在，且与 `plugin/Cargo.toml` 固定的 SDK tag 一致：

```bash
ls wit/phira-plugin.wit
```

### wit-bindgen 未安装

```toml
[dependencies]
wit-bindgen = "0.57"
```

### 编译缺少 C 编译器

```bash
# Ubuntu/Debian
apt install build-essential cmake
# macOS
xcode-select --install
```

### 编译慢

```bash
cargo install sccache
export RUSTC_WRAPPER=sccache
cargo build -p hsnphira-v2-pmp-plugin --target wasm32-unknown-unknown
```

### 插件未加载 / 接口 404

1. `pmp exec "plugin list"` 是否列出 `hsnphira-v2-pmp-plugin`；没有则看 `pmpd` 日志。
2. 确认文件在 `plugins_dir`（systemd 标准安装 `/var/lib/pmpd/plugins`），且 `.wasm` 与当前 Release 所需的 `.capabilities.json` / `.manifest.json` 同名基。
3. 确认 PMP 版本支持 manifest v2（≥ 1.0.116）；`1.0.115` 及更早会拒绝加载。
4. 确认 PMP 已重启（`sudo systemctl restart pmpd`）。

### SSE 事件不显示或仍是旧事件名

参见 [`docs/hsnphira-v2-to-pmp-plugin.md`](docs/hsnphira-v2-to-pmp-plugin.md) 的「SSE 事件映射」与常见问题；旧版插件会直接透传 PMP 的 snake_case 事件名。确认加载的是当前 Release 的 `.wasm`，且 PMP 版本与插件兼容。

### SSE / API 访问失败

1. 先确认插件已加载：`pmp exec "plugin list"`，并查看 `pmpd` 日志中的插件加载/能力错误。
2. 确认前端访问的是 PMP 的 HTTP 端口（默认 `12347`，经反向代理）且与前端同源，或已在 `server_config.yml` 配置 `cors_allow_origins`。
3. 插件端点不使用旧 HSNPhira 的 API token，也不需要 `RoomMonitorAuthenticate`；若通过公网访问，请在反向代理层加访问控制（不要直接暴露 `http_port`）。`RoomMonitorAuthenticate` 只用于 PMP 的游戏协议房间监视器（`HSN_SECRET_KEY` 派生的 `Vec<u8>` key），与前端 SSE 无关。
