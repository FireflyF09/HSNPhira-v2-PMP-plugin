//! HSNPhira v2 Frontend Web API Plugin for Phira-mp+
//!
//! WIT/component-model plugin. Registers HTTP routes via host API and handles
//! requests via the `on_api` export.
//!
//! Build: cargo build --target wasm32-unknown-unknown --release
//! Then:  wasm-tools component new <file>.wasm -o <file>.component.wasm

phira_plugin_sdk::wit_bindgen!("phira-plugin-v3");
export!(HSNPhiraPlugin);

use crate::phira::plugin::phira_host;
use hsnphira_v2_contract::{map_room_entry, map_room_v2, translate_sse_message};
use serde_json::{json, Value};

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
        Err(error) => http_error(500, error),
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
            version: env!("CARGO_PKG_VERSION").to_string(),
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
                // The host percent-decodes route parameters before dispatch;
                // the plugin must pass the name through without re-encoding.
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

            // ── SSE event translation（映射到 HSNPhira v2 契约）──────
            "sse:translate" => {
                let message = _serde_args.first().cloned().unwrap_or_else(|| json!({}));
                translate_sse_message(&message)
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
