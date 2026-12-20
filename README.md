# HSNPhira v2 Web API Plugin for Phira-mp+

HSNPhira v2 前端所需的 Web API 端点，以 WASM 插件形式运行在 Phira-mp+ 上。

## 功能

提供 HSNPhira v2 前端所需的 REST API 端点：

- **访客统计** — 唯一访客数量（unique_visitor_count）和累计访问人次（total_visit_count）
- **房间 API** — 房间列表、详情
- **游玩时间排行** — 在线时长排行
- **房间事件流** — SSE 实时房间事件

## 快速部署（下载发行版 .wasm）

无需本地编译，直接从 GitHub Releases 下载预构建的 WASM 插件文件。

插件的能力声明（manifest v2：`state.read` + `http`）已内嵌在 `.wasm` 顶层的 `pmp-manifest` custom section 中：

- **Phira-mp+ ≥ 2.2.0**：只需下载 `.wasm`。
- **未支持内嵌 manifest 的版本**（Phira-mp+ 2.1.x，以及支持 manifest v2 的 2.0.x / 1.0.116）：额外下载同名的 `hsnphira-v2-pmp-plugin.manifest.json` 放在 `.wasm` 同级目录（同文件名基）作为回退；这些 host 不支持内嵌 manifest，会读取该文件。
- **Phira-mp+ 1.0.115 及更早**：不支持 manifest v2，请升级到 ≥ 2.2.0。
- 旧的 `hsnphira-v2-pmp-plugin.capabilities.json` sidecar 已移除，不再需要下载。

```bash
# 1. 创建插件目录
mkdir -p /path/to/phira-mp-plus/plugins

# 2. 下载最新 Release 的 .wasm（已内嵌 manifest v2）
wget -O /path/to/phira-mp-plus/plugins/hsnphira-v2-pmp-plugin.wasm \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/latest/download/hsnphira-v2-pmp-plugin.wasm

# 3. 兼容未支持内嵌 manifest 的 host（2.1.x / 2.0.x / 1.0.116）：同目录再放一份 manifest 作为回退（2.2.0+ 可跳过）
wget -O /path/to/phira-mp-plus/plugins/hsnphira-v2-pmp-plugin.manifest.json \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/latest/download/hsnphira-v2-pmp-plugin.manifest.json

# 4. 重启服务器
systemctl restart phira-mp-plus

# 5. 验证
plugin list                    # 检查 hsnphira-v2-pmp-plugin 已加载
curl http://localhost:12347/api/rooms/info
```

> 发行版 .wasm 与 manifest 文件来自 GitHub Releases → 选择最新版本 → Assets 下载。Phira-mp+ 1.0.115 及更早不支持 manifest v2，请升级到 ≥ 2.2.0。

## 能力声明（manifest v2）

插件能力统一声明在 [`deploy/hsnphira-v2-pmp-plugin.manifest.json`](deploy/hsnphira-v2-pmp-plugin.manifest.json)（manifest v2，与 Phira-mp+ 的 `<stem>.manifest.json` 同格式）：

- `schema_version` 为 `2`，`name` 为稳定插件 ID `hsnphira-v2-pmp-plugin`，`version` 与 `plugin/Cargo.toml` 保持一致（`Bump Version` 工作流会同步更新两处），`api_version` 为 `3`。
- 当前声明能力：`state.read`、`http`（`http` 为敏感能力，必须显式声明）。
- 发布与本地构建时由 [`scripts/embed_manifest.py`](scripts/embed_manifest.py) 把同一份 JSON 作为 WASM 顶层 custom section `pmp-manifest` 内嵌进 `.wasm`：幂等（相同 manifest 不重复追加），已存在不同/重复 section 时会清理并替换为唯一一份；`--check` 校验已嵌入内容，`--validate` 可单独校验 manifest 与 `Cargo.toml` 版本一致，`--expect-version` 用于 release 工作流校验 manifest 版本等于发布版本。脚本仅依赖 Python 3 标准库，并带有伪造 WASM 字节的自测 [`scripts/test_embed_manifest.py`](scripts/test_embed_manifest.py)。
- host 能力声明读取顺序：内嵌 `pmp-manifest` → 同级 `<stem>.manifest.json` → 旧 `<stem>.capabilities.json` → 默认授予。
- 旧 `capabilities.json` sidecar 已从本仓库移除，不再作为发布资产；产品侧的旧 sidecar 兼容回退仅在 host 没有找到内嵌 manifest 或同级 manifest 时读取已有旧文件。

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

Cargo 会按 `plugin/Cargo.toml` 中固定的 tag（`v1.0.115`）自动获取 `phira-plugin-sdk`。仓库内的 `wit/phira-plugin.wit` 是同一 tag 的同步副本，无需额外下载或建软链；升级 SDK tag 时需同时更新该文件（CI 会校验两者一致）。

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

> 前端与 PMP HTTP 不同源时，需要在 PMP 的 `server_config.yml` 配置 `cors_allow_origins`。


### 1. 从 Release 下载（推荐）

```bash
# 已内嵌 manifest v2，Phira-mp+ ≥ 2.2.0 只需这一个文件
wget -O /path/to/phira-mp-plus/plugins/hsnphira-v2-pmp-plugin.wasm \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/latest/download/hsnphira-v2-pmp-plugin.wasm

# 兼容未支持内嵌 manifest 的 host（2.1.x / 2.0.x / 1.0.116）：同目录放一份同级 manifest 作为回退（2.2.0+ 可跳过）
wget -O /path/to/phira-mp-plus/plugins/hsnphira-v2-pmp-plugin.manifest.json \
  https://github.com/FireflyF09/HSNPhira-v2-PMP-plugin/releases/latest/download/hsnphira-v2-pmp-plugin.manifest.json
```

### 2. 或从本地构建复制

```bash
# 按上文「构建」步骤编译后，组件产物已内嵌 manifest v2
cp target/wasm32-unknown-unknown/release/hsnphira_v2_pmp_plugin.component.wasm \
   /path/to/phira-mp-plus/plugins/hsnphira-v2-pmp-plugin.wasm

# 仅未支持内嵌 manifest 的 host 需要（2.1.x / 2.0.x / 1.0.116）；2.2.0+ 已内嵌，可跳过
cp deploy/hsnphira-v2-pmp-plugin.manifest.json \
   /path/to/phira-mp-plus/plugins/
```

### 3. 验证

```bash
plugin list                                   # 检查已加载
plugin info hsnphira-v2-pmp-plugin            # 查看详情
curl http://localhost:12347/api/rooms/info    # HTTP 验证
```

## API 端点

| 路由 | 方法 | 用途 |
|------|------|------|
| `/api/auth/visited/count` | GET | 唯一访客数量（人数，`COUNT(*) FROM mp_users`） |
| `/api/auth/visitor/count` | GET | 总访问人次（人次，含同一用户多次登录） |
| `/api/auth/visit/total` | GET | 总访问人次（同 `visitor/count`，全称） |
| `/api/rooms` | GET | 房间列表（gooophira-mp 兼容格式） |
| `/api/rooms/info` | GET | 房间列表 |
| `/api/rooms/info/:name` | GET | 单房间详情 |
| `/api/rooms/listen` | SSE | 房间事件流 |
| `/rankapi/playtime_leaderboard` | GET | 游玩时间排行榜 |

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
