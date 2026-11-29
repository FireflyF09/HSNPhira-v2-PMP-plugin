//! HSNPhira v2 Frontend Web API Plugin for Phira-mp+
//!
//! WIT/component-model plugin. Registers HTTP routes via host API and handles
//! requests via the `on_api` export.
//!
//! Build: cargo build --target wasm32-unknown-unknown --release
//! Then:  wasm-tools component new <file>.wasm -o <file>.component.wasm

phira_plugin_sdk::wit_bindgen!("phira-plugin-v3");
export!(HSNPhiraPlugin);

use serde_json::{json, Value};
use crate::phira::plugin::phira_host;

struct HSNPhiraPlugin;

/// Call the host's generic API query (server_state_query dispatch).
fn host_api(method: &str, args: &[Value]) -> Result<Value, String> {
    let wit_args: Vec<JsonValue> = args.iter().map(json_value_to_wit).collect();
    match phira_host::api_call(method, &wit_args) {
        ApiResult::Ok(value) => Ok(wit_json_to_serde(&value)),
        ApiResult::Error(e) => Err(e),
    }
}

fn register_route(path: &str) -> Result<(), String> {
    host_api(
        "http.register_route",
        &[json!({"path": path, "plugin": "hsnphira-v2-pmp-plugin"})],
    )
    .map(|_| ())
}

/// Error body carrying the HTTP status the host should answer with.
///
/// The host maps `http_status` in the 4xx/5xx range onto the real response
/// status; without it every plugin error would be a 200 with an error body.
fn http_error(status: u16, message: impl Into<String>) -> Value {
    json!({"http_status": status, "error": message.into()})
}

/// 将 PMP `rooms.list` 快照转换为 gooophira-mp `/api/rooms` 兼容格式。
///
/// gooophira-mp 的公开房间列表结构（`internal/server/api/httpapi/public.go`）：
/// ```json
/// {"rooms": [{"roomid","cycle","lock","host":{"name","id"},"state",
///            "chart":{"name","id"},"players":[{"name","id"}]}], "total": N}
/// ```
/// `state` 取值：`select_chart` / `waiting_for_ready` / `playing`。
///
/// 房间过滤：PMP `rooms.list` 已经过滤隐藏房间（`hidden` flag 与 `-` 前缀
/// 默认隐藏），此处直接信任该结果，不再重复过滤。
fn rooms_compat_list() -> Value {
    let raw = host_api("rooms.list", &[]).unwrap_or(json!([]));
    let mut rooms = Vec::new();
    let mut total = 0usize;
    if let Some(arr) = raw.as_array() {
        for entry in arr {
            if let Some(mapped) = map_room_entry(entry) {
                let players = mapped
                    .get("players")
                    .and_then(|p| p.as_array())
                    .map(|p| p.len())
                    .unwrap_or(0);
                total += players;
                rooms.push(mapped);
            }
        }
    }
    rooms.sort_by(|a, b| {
        a.get("roomid").and_then(|v| v.as_str()).unwrap_or("").cmp(
            b.get("roomid").and_then(|v| v.as_str()).unwrap_or(""),
        )
    });
    json!({"rooms": rooms, "total": total})
}

/// 将一条 PMP `rooms.list` 快照（`{name, data}`）映射为 gooophira 房间条目。
/// 纯函数（无主机调用），便于单元测试。
fn map_room_entry(entry: &Value) -> Option<Value> {
    let name = entry.get("name").and_then(|v| v.as_str()).unwrap_or("");
    if name.is_empty() {
        return None;
    }
    let data = entry.get("data").cloned().unwrap_or(json!({}));
    let state = room_state_compat(data.get("state").and_then(|v| v.as_str()).unwrap_or(""));
    let locked = data.get("locked").and_then(|v| v.as_bool()).unwrap_or(false);
    let cycle = data.get("cycle").and_then(|v| v.as_bool()).unwrap_or(false);

    // host：优先 host_user{name,id}；退化到 host 数值 id。
    // tphira-mp api.md：host.id / chart.id 为字符串，players[].id 为整数。
    let host = match data.get("host_user") {
        Some(h) if h.is_object() => json!({
            "name": h.get("name").and_then(|v| v.as_str()).unwrap_or(""),
            "id": h.get("id").map(|v| v.to_string()).unwrap_or_else(|| "0".into()),
        }),
        _ => {
            let hid = data.get("host").and_then(|v| v.as_i64()).unwrap_or(-1);
            json!({"name": hid.to_string(), "id": hid.to_string()})
        }
    };

    // chart：chart_info{id,name}；无谱面时为 null。
    let chart = data.get("chart_info").and_then(|c| {
        if c.is_object() {
            Some(json!({
                "name": c.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                "id": c.get("id").map(|v| v.to_string()).unwrap_or_else(|| "0".into()),
            }))
        } else {
            None
        }
    });

    // players：users_info[{id,name}] → {name,id}。
    let mut players = Vec::new();
    if let Some(users) = data.get("users_info").and_then(|u| u.as_array()) {
        for u in users {
            players.push(json!({
                "name": u.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                "id": u.get("id").cloned().unwrap_or(json!(0)),
            }));
        }
    }

    Some(json!({
        "roomid": name,
        "cycle": cycle,
        "lock": locked,
        "host": host,
        "state": state,
        "chart": chart,
        "players": players,
    }))
}

/// PMP `state` 字符串（`SELECTING_CHART`/`WAITING_FOR_READY`/`PLAYING`）→
/// gooophira `roomStateString` 输出（`select_chart`/`waiting_for_ready`/`playing`）。
fn room_state_compat(state: &str) -> &'static str {
    match state {
        "PLAYING" => "playing",
        "WAITING_FOR_READY" => "waiting_for_ready",
        _ => "select_chart",
    }
}

/// 将 PMP `rooms.list`/`rooms.by_name` 快照（`{name, data}`）转换为
/// HSNPhira v2 后端 `/api/rooms/info` 兼容格式。
///
/// V2 格式（docs.phira.htadiy.com v2/backend）：
/// ```json
/// {"name": 房间名, "data": {
///   "host": int, "users": [int], "lock": bool, "cycle": bool,
///   "chart": int|null, "state": "SELECTING_CHART|WAITING_FOR_READY|PLAYING",
///   "playing_users": [int],
///   "rounds": [{"chart": int, "records": [{
///     "id": int, "player": int, "score": int, "perfect": int, "good": int,
///     "bad": int, "miss": int, "max_combo": int, "accuracy": float,
///     "full_combo": bool, "std": float, "std_score": float }]}]}}
/// ```
/// 仅提取 V2 契约字段；`records[].id` 用序号合成（PMP 无记录 ID 概念，
/// V2 前端只将其作为唯一 key 使用）。
fn map_room_v2(snapshot: &Value) -> Option<Value> {
    let name = snapshot.get("name").and_then(|v| v.as_str()).unwrap_or("");
    if name.is_empty() {
        return None;
    }
    let data = snapshot.get("data").cloned().unwrap_or(json!({}));

    let mut rounds = Vec::new();
    if let Some(arr) = data.get("rounds").and_then(|r| r.as_array()) {
        for r in arr {
            let chart = r
                .get("chart")
                .or_else(|| r.get("chart_id"))
                .cloned()
                .unwrap_or(Value::Null);
            let mut records = Vec::new();
            if let Some(recs) = r.get("records").and_then(|x| x.as_array()) {
                for (idx, rec) in recs.iter().enumerate() {
                    records.push(json!({
                        "id": idx,
                        "player": rec.get("player").cloned().unwrap_or(json!(0)),
                        "score": rec.get("score").cloned().unwrap_or(json!(0)),
                        "perfect": rec.get("perfect").cloned().unwrap_or(json!(0)),
                        "good": rec.get("good").cloned().unwrap_or(json!(0)),
                        "bad": rec.get("bad").cloned().unwrap_or(json!(0)),
                        "miss": rec.get("miss").cloned().unwrap_or(json!(0)),
                        "max_combo": rec.get("max_combo").cloned().unwrap_or(json!(0)),
                        "accuracy": rec.get("accuracy").cloned().unwrap_or(json!(0.0)),
                        "full_combo": rec.get("full_combo").cloned().unwrap_or(json!(false)),
                        "std": rec.get("std").cloned().unwrap_or(json!(0.0)),
                        "std_score": rec.get("std_score").cloned().unwrap_or(json!(0.0)),
                    }));
                }
            }
            rounds.push(json!({ "chart": chart, "records": records }));
        }
    }

    Some(json!({
        "name": name,
        "data": {
            "host": data.get("host").cloned().unwrap_or(json!(-1)),
            "users": data.get("users").cloned().unwrap_or(json!([])),
            "lock": data.get("lock").cloned().unwrap_or_else(|| data.get("locked").cloned().unwrap_or(json!(false))),
            "cycle": data.get("cycle").cloned().unwrap_or_else(|| data.get("cycling").cloned().unwrap_or(json!(false))),
            "chart": data.get("chart").cloned().unwrap_or(Value::Null),
            "state": data.get("state").cloned().unwrap_or(json!("SELECTING_CHART")),
            "playing_users": data.get("playing_users").cloned().unwrap_or(json!([])),
            "rounds": rounds,
        }
    }))
}

/// `/api/rooms/info`：全部房间 → V2 数组格式。
fn rooms_v2_list() -> Value {
    match host_api("rooms.list", &[]) {
        Ok(raw) => {
            let mut list = Vec::new();
            if let Some(arr) = raw.as_array() {
                for entry in arr {
                    if let Some(mapped) = map_room_v2(entry) {
                        list.push(mapped);
                    }
                }
            }
            json!(list)
        }
        Err(e) => json!({"error": e}),
    }
}

impl Guest for HSNPhiraPlugin {
    fn init() -> Result<(), String> {
        // Propagate registration failures: a plugin that silently registers no
        // routes looks healthy but answers 404 for the whole API surface.
        for path in &[
            "/api/auth/visited/count",
            "/api/auth/visitor/count",
            "/api/auth/visit/total",
            "/api/rooms",
            "/api/rooms/info",
            "/api/rooms/info/:name",
            "/rankapi/playtime_leaderboard",
        ] {
            register_route(path)
                .map_err(|error| format!("register route {path}: {error}"))?;
        }
        // Register SSE stream for /api/rooms/listen.
        // event_types use server-side RoomEvent::event_type() names.
        host_api("sse.register_stream", &[json!({
            "path": "/api/rooms/listen",
            "plugin": "hsnphira-v2-pmp-plugin",
            "event_types": ["create_room", "update_room", "join_room",
                "leave_room", "player_score", "start_round"],
        })])
        .map_err(|error| format!("register SSE /api/rooms/listen: {error}"))?;
        Ok(())
    }

    fn get_info() -> PluginInfo {
        PluginInfo {
            name: "hsnphira-v2-pmp-plugin".to_string(),
            version: "0.1.0".to_string(),
            author: "FireflyF09".to_string(),
            description: "HSNPhira v2 Frontend Web API".to_string(),
        }
    }

    fn cleanup() {}

    fn on_event(_event: PluginEvent) -> Result<bool, String> {
        Ok(false)
    }

    fn on_api(method: String, args: Vec<JsonValue>) -> ApiResult {
        let _serde_args: Vec<Value> = args.iter().map(wit_json_to_serde).collect();
        let result = match method.as_str() {
            "/api/auth/visited/count" => {
                // 唯一已访问用户数（mp_users 行数）；契约见 docs，返回对象而非裸整数。
                match host_api("auth.unique_visitor_count", &[]) {
                    Ok(count) => json!({"visited_count": count}),
                    Err(error) => http_error(500, error),
                }
            }

            "/api/auth/visitor/count" => {
                // 总访问人次（mp_user_visits 行数，同一用户多次登录累加）。
                match host_api("auth.total_visit_count", &[]) {
                    Ok(count) => json!({"visitor_count": count}),
                    Err(error) => http_error(500, error),
                }
            }

            "/api/auth/visit/total" => {
                match host_api("auth.total_visit_count", &[]) {
                    Ok(count) => json!({"total_visits": count}),
                    Err(error) => http_error(500, error),
                }
            }

            "/api/rooms" => rooms_compat_list(),

            "/api/rooms/info" => rooms_v2_list(),

            "/api/rooms/info/:name" => {
                let name = _serde_args.get(0).and_then(|v| v.as_str()).unwrap_or("");
                if name.is_empty() {
                    http_error(400, "missing room name")
                } else {
                    match host_api("rooms.by_name", &[json!(name)]) {
                        Ok(data) => map_room_v2(&data)
                            .unwrap_or_else(|| http_error(404, "not_found")),
                        Err(_) => http_error(404, "not_found"),
                    }
                }
            }

            "/rankapi/playtime_leaderboard" => {
                match host_api("playtime.leaderboard", &[]) {
                    Ok(data) => data,
                    Err(_) => json!({
                        "success": false,
                        "data": [],
                        "timestamp": "1970-01-01T00:00:00Z",
                        "total_users": 0,
                    }),
                }
            }

            // ── SSE event translation（透传服务端格式）──────────────
            "sse:translate" => {
                let obj = _serde_args.get(0)
                    .and_then(|v| v.as_object()).cloned().unwrap_or_default();
                let raw_type = obj.get("event_type")
                    .and_then(|v| v.as_str()).unwrap_or("").to_string();
                let raw_data: Value = obj.get("data")
                    .and_then(|v| v.as_str())
                    .and_then(|s| serde_json::from_str(s).ok())
                    .unwrap_or(json!({}));
                // 透传：type 用服务端 snake_case，字段保持 room/user/data/record。
                let mut payload = json!({"type": raw_type});
                if let Some(o) = raw_data.as_object() {
                    payload.as_object_mut().unwrap().extend(o.clone());
                }
                payload
            }

            _ => http_error(404, format!("unknown route: {method}")),
        };
        ApiResult::Ok(json_value_to_wit(&result))
    }
}

fn json_value_to_wit(value: &Value) -> JsonValue {
    match value {
        Value::Null => JsonValue::Null,
        Value::Bool(b) => JsonValue::Flag(*b),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() { JsonValue::Integer(i) }
            else if let Some(f) = n.as_f64() { JsonValue::Float(f) }
            else { JsonValue::Text(n.to_string()) }
        }
        Value::String(s) => JsonValue::Text(s.clone()),
        Value::Array(arr) => JsonValue::Array(serde_json::to_string(arr).unwrap_or_default()),
        Value::Object(obj) => JsonValue::Object(serde_json::to_string(obj).unwrap_or_default()),
    }
}

fn wit_json_to_serde(value: &JsonValue) -> Value {
    match value {
        JsonValue::Null => Value::Null,
        JsonValue::Flag(b) => Value::Bool(*b),
        JsonValue::Integer(i) => json!(*i),
        JsonValue::Float(f) => json!(*f),
        JsonValue::Text(s) => Value::String(s.clone()),
        JsonValue::Array(s) | JsonValue::Object(s) => {
            serde_json::from_str(s).unwrap_or(Value::String(s.clone()))
        }
    }
}
