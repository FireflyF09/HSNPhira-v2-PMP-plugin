//! HSNPhira v2 wire contract used by the Phira-mp+ plugin.
//!
//! The plugin receives Phira-mp+ room events in snake_case and exposes the
//! HSNPhira v2 REST/SSE shapes. This crate keeps the translation pure so it can
//! be unit-tested on the host without a WASM runtime or host bindings.

use serde_json::{json, Value};

/// Translate a host `sse:translate` request into the object published to an
/// HSNPhira v2 SSE client.
///
/// The host calls the plugin with `{"event_type": "<server event>",
/// "data": "<json string>"}`. The returned object always carries a `type`
/// field: the host uses it for the SSE `event:` name and also serializes the
/// whole object into `data:`.
pub fn translate_sse_message(message: &Value) -> Value {
    let event_type = message
        .get("event_type")
        .and_then(Value::as_str)
        .unwrap_or("");
    let payload = parse_event_payload(message.get("data"));
    translate_sse_event(event_type, &payload)
}

/// Translate one Phira-mp+ room event payload to the HSNPhira v2 contract.
///
/// Known events are mapped to the v2 names (`RoomCreate`, `RoomModify`,
/// `RoomJoin`, `RoomLeave`, `RoundComplete`) and fields (`room_id`,
/// `user_id`, `data`). Unknown events are passed through unchanged apart from
/// the `type` field, which keeps the original server event name.
pub fn translate_sse_event(event_type: &str, payload: &Value) -> Value {
    let room_id = payload.get("room").cloned().unwrap_or(Value::Null);
    match event_type {
        "create_room" => json!({
            "type": "RoomCreate",
            "room_id": room_id,
            "data": payload.get("data").cloned().unwrap_or_else(|| json!({})),
        }),
        "update_room" => json!({
            "type": "RoomModify",
            "room_id": room_id,
            "data": payload.get("data").cloned().unwrap_or_else(|| json!({})),
        }),
        "join_room" => json!({
            "type": "RoomJoin",
            "room_id": room_id,
            "user_id": payload.get("user").cloned().unwrap_or(Value::Null),
        }),
        "leave_room" => json!({
            "type": "RoomLeave",
            "room_id": room_id,
            "user_id": payload.get("user").cloned().unwrap_or(Value::Null),
        }),
        // The v2 contract has no standalone score event. Live scores are
        // delivered as a room-data increment so clients that render them can
        // consume `data.record`; clients that do not need live scores ignore it.
        "player_score" => json!({
            "type": "RoomModify",
            "room_id": room_id,
            "data": {
                "record": payload.get("record").cloned().unwrap_or(Value::Null),
            },
        }),
        // The v2 RoundComplete event only identifies the room. Round details
        // (chart and records) are available from `/api/rooms/info`.
        "start_round" => json!({
            "type": "RoundComplete",
            "room_id": room_id,
        }),
        _ => passthrough(event_type, payload),
    }
}

fn parse_event_payload(value: Option<&Value>) -> Value {
    match value {
        Some(Value::String(raw)) => serde_json::from_str(raw).unwrap_or_else(|_| json!({})),
        Some(Value::Object(_)) => value.cloned().unwrap_or_else(|| json!({})),
        _ => json!({}),
    }
}

fn passthrough(event_type: &str, payload: &Value) -> Value {
    let mut object = payload.as_object().cloned().unwrap_or_default();
    object.insert("type".to_string(), Value::String(event_type.to_string()));
    Value::Object(object)
}

/// Map one Phira-mp+ `rooms.list` entry (`{name, data}`) to the
/// gooophira-mp `/api/rooms` shape.
///
/// `state` is emitted as `select_chart` / `waiting_for_ready` / `playing`.
/// Hidden rooms are filtered by Phira-mp+ before the plugin sees them.
pub fn map_room_entry(entry: &Value) -> Option<Value> {
    let name = entry.get("name").and_then(Value::as_str).unwrap_or("");
    if name.is_empty() {
        return None;
    }
    let data = entry.get("data").cloned().unwrap_or_else(|| json!({}));
    let state = room_state_compat(data.get("state").and_then(Value::as_str).unwrap_or(""));
    let locked = data.get("locked").and_then(Value::as_bool).unwrap_or(false);
    let cycle = data.get("cycle").and_then(Value::as_bool).unwrap_or(false);

    // host: prefer host_user{name,id}; fall back to the numeric host id.
    // The public API below uses string ids for host and chart.
    let host = match data.get("host_user") {
        Some(host) if host.is_object() => json!({
            "name": host.get("name").and_then(Value::as_str).unwrap_or(""),
            "id": host.get("id").and_then(id_string).unwrap_or_else(|| "0".into()),
        }),
        _ => {
            let host_id = data.get("host").and_then(Value::as_i64).unwrap_or(-1);
            json!({"name": host_id.to_string(), "id": host_id.to_string()})
        }
    };

    let chart = data.get("chart_info").and_then(|chart| {
        if chart.is_object() {
            Some(json!({
                "name": chart.get("name").and_then(Value::as_str).unwrap_or(""),
                "id": chart.get("id").and_then(id_string).unwrap_or_else(|| "0".into()),
            }))
        } else {
            None
        }
    });

    let mut players = Vec::new();
    if let Some(users) = data.get("users_info").and_then(Value::as_array) {
        for user in users {
            players.push(json!({
                "name": user.get("name").and_then(Value::as_str).unwrap_or(""),
                "id": user.get("id").cloned().unwrap_or(json!(0)),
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

/// Map one Phira-mp+ `rooms.list` / `rooms.by_name` snapshot (`{name, data}`)
/// to the HSNPhira v2 `/api/rooms/info` shape.
pub fn map_room_v2(snapshot: &Value) -> Option<Value> {
    let name = snapshot.get("name").and_then(Value::as_str).unwrap_or("");
    if name.is_empty() {
        return None;
    }
    let data = snapshot.get("data").cloned().unwrap_or_else(|| json!({}));

    let mut rounds = Vec::new();
    if let Some(arr) = data.get("rounds").and_then(Value::as_array) {
        for round in arr {
            let chart = round
                .get("chart")
                .or_else(|| round.get("chart_id"))
                .cloned()
                .unwrap_or(Value::Null);
            let mut records = Vec::new();
            if let Some(recs) = round.get("records").and_then(Value::as_array) {
                for (index, record) in recs.iter().enumerate() {
                    // Phira-mp+ exposes the real record id as `id`; older
                    // snapshots may use `record_id`. The array index is only a
                    // last-resort client-side key.
                    let record_id = record
                        .get("id")
                        .filter(|value| !value.is_null())
                        .or_else(|| record.get("record_id").filter(|value| !value.is_null()))
                        .cloned()
                        .unwrap_or_else(|| json!(index));
                    records.push(json!({
                        "id": record_id,
                        "player": record.get("player").cloned().unwrap_or(json!(0)),
                        "score": record.get("score").cloned().unwrap_or(json!(0)),
                        "perfect": record.get("perfect").cloned().unwrap_or(json!(0)),
                        "good": record.get("good").cloned().unwrap_or(json!(0)),
                        "bad": record.get("bad").cloned().unwrap_or(json!(0)),
                        "miss": record.get("miss").cloned().unwrap_or(json!(0)),
                        "max_combo": record.get("max_combo").cloned().unwrap_or(json!(0)),
                        "accuracy": record.get("accuracy").cloned().unwrap_or(json!(0.0)),
                        "full_combo": record.get("full_combo").cloned().unwrap_or(json!(false)),
                        "std": record.get("std").cloned().unwrap_or(json!(0.0)),
                        "std_score": record.get("std_score").cloned().unwrap_or(json!(0.0)),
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

/// Map a Phira-mp+ room state to the gooophira-mp state string.
pub fn room_state_compat(state: &str) -> &'static str {
    match state {
        "PLAYING" => "playing",
        "WAITING_FOR_READY" => "waiting_for_ready",
        _ => "select_chart",
    }
}

fn id_string(value: &Value) -> Option<String> {
    match value {
        Value::String(value) => Some(value.clone()),
        Value::Number(value) => Some(value.to_string()),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn host_message(event_type: &str, payload: Value) -> Value {
        json!({"event_type": event_type, "data": payload.to_string()})
    }

    #[test]
    fn create_room_maps_to_room_create() {
        let mapped = translate_sse_message(&host_message(
            "create_room",
            json!({"room": "alpha", "data": {"host": 1, "users": [1]}}),
        ));
        assert_eq!(
            mapped,
            json!({
                "type": "RoomCreate",
                "room_id": "alpha",
                "data": {"host": 1, "users": [1]},
            })
        );
    }

    #[test]
    fn update_room_maps_to_room_modify() {
        let mapped = translate_sse_message(&host_message(
            "update_room",
            json!({"room": "alpha", "data": {"state": "PLAYING"}}),
        ));
        assert_eq!(
            mapped,
            json!({
                "type": "RoomModify",
                "room_id": "alpha",
                "data": {"state": "PLAYING"},
            })
        );
    }

    #[test]
    fn join_room_maps_to_room_join() {
        let mapped = translate_sse_message(&host_message(
            "join_room",
            json!({"room": "alpha", "user": 16}),
        ));
        assert_eq!(
            mapped,
            json!({"type": "RoomJoin", "room_id": "alpha", "user_id": 16})
        );
        assert!(mapped.get("room").is_none());
        assert!(mapped.get("user").is_none());
    }

    #[test]
    fn leave_room_maps_to_room_leave() {
        let mapped = translate_sse_message(&host_message(
            "leave_room",
            json!({"room": "alpha", "user": 16}),
        ));
        assert_eq!(
            mapped,
            json!({"type": "RoomLeave", "room_id": "alpha", "user_id": 16})
        );
    }

    #[test]
    fn player_score_maps_to_room_modify_record() {
        let record = json!({
            "id": 42,
            "player": 16,
            "score": 1000000,
            "accuracy": 1.0,
        });
        let mapped = translate_sse_message(&host_message(
            "player_score",
            json!({"room": "alpha", "record": record.clone()}),
        ));
        assert_eq!(
            mapped,
            json!({
                "type": "RoomModify",
                "room_id": "alpha",
                "data": {"record": record},
            })
        );
    }

    #[test]
    fn start_round_maps_to_round_complete() {
        let mapped = translate_sse_message(&host_message(
            "start_round",
            json!({"room": "alpha", "round": {"chart": 7, "records": []}}),
        ));
        assert_eq!(mapped, json!({"type": "RoundComplete", "room_id": "alpha"}));
    }

    #[test]
    fn unknown_events_pass_through_with_original_type() {
        let mapped = translate_sse_message(&host_message(
            "server_notice",
            json!({"room": "alpha", "custom": true}),
        ));
        assert_eq!(
            mapped,
            json!({"type": "server_notice", "room": "alpha", "custom": true})
        );
    }

    #[test]
    fn malformed_payload_keeps_a_valid_event_envelope() {
        let mapped = translate_sse_message(&json!({
            "event_type": "join_room",
            "data": "not-json",
        }));
        assert_eq!(
            mapped,
            json!({"type": "RoomJoin", "room_id": null, "user_id": null})
        );
    }

    #[test]
    fn room_entry_maps_gooophira_fields() {
        let entry = json!({
            "name": "alpha",
            "data": {
                "state": "PLAYING",
                "locked": true,
                "cycle": false,
                "host_user": {"id": 1, "name": "Host"},
                "chart_info": {"id": 2, "name": "Chart"},
                "users_info": [
                    {"id": 3, "name": "P1"},
                    {"id": 4, "name": "P2"}
                ]
            }
        });
        let mapped = map_room_entry(&entry).expect("room should map");
        assert_eq!(mapped["roomid"], json!("alpha"));
        assert_eq!(mapped["state"], json!("playing"));
        assert_eq!(mapped["lock"], json!(true));
        assert_eq!(mapped["host"], json!({"id": "1", "name": "Host"}));
        assert_eq!(mapped["chart"], json!({"id": "2", "name": "Chart"}));
        assert_eq!(mapped["players"][0], json!({"id": 3, "name": "P1"}));
        assert_eq!(mapped["players"][1], json!({"id": 4, "name": "P2"}));
    }

    #[test]
    fn room_entry_keeps_string_ids_unquoted() {
        let entry = json!({
            "name": "alpha",
            "data": {
                "host_user": {"id": "42", "name": "Host"},
                "chart_info": {"id": "7", "name": "Chart"}
            }
        });
        let mapped = map_room_entry(&entry).expect("room should map");
        assert_eq!(mapped["host"]["id"], json!("42"));
        assert_eq!(mapped["chart"]["id"], json!("7"));
    }

    #[test]
    fn room_entry_requires_a_name() {
        assert!(map_room_entry(&json!({"data": {}})).is_none());
    }

    #[test]
    fn room_v2_prefers_real_record_ids_and_falls_back_to_index() {
        let snapshot = json!({
            "name": "alpha",
            "data": {
                "rounds": [{
                    "chart": 7,
                    "records": [
                        {"id": 42, "player": 1, "score": 10},
                        {"record_id": 9, "player": 2, "score": 20},
                        {"player": 3, "score": 30}
                    ]
                }]
            }
        });
        let mapped = map_room_v2(&snapshot).expect("room should map");
        let records = mapped["data"]["rounds"][0]["records"]
            .as_array()
            .expect("records should be an array");
        assert_eq!(records[0]["id"], json!(42));
        assert_eq!(records[1]["id"], json!(9));
        assert_eq!(records[2]["id"], json!(2));
    }

    #[test]
    fn room_v2_requires_a_name() {
        assert!(map_room_v2(&json!({"data": {}})).is_none());
    }
}
