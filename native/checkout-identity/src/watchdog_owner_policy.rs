//! owner: WatchdogOwnerPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_run_owner.py, watchdog_owner_policy_tests.rs, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_watchdog_phase2_native tests.test_agent_run_owner.

use serde_json::{json, Map, Value};

pub(super) struct WatchdogOwnerPolicy;

impl WatchdogOwnerPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "runtime_name" => runtime_name(obj),
            "parse_proc_stat" => parse_proc_stat(obj),
            "select_anchor" => select_anchor(obj),
            "evaluate_liveness" => evaluate_liveness(obj),
            _ => None,
        }
    }
}

fn runtime_of(name: &str) -> &'static str {
    match name {
        "agy" | "agy-real" => "antigravity",
        "codex" => "codex",
        "claude" => "claude",
        "grok" => "grok",
        "muse" => "muse",
        _ if name.starts_with("grok-macos") || name.starts_with("grok-linux") => "grok",
        _ if name.starts_with("muse-bin-") => "muse",
        _ => "",
    }
}

fn runtime_name(obj: &Map<String, Value>) -> Option<Value> {
    let name = obj.get("name")?.as_str()?;
    Some(json!({"runtime": runtime_of(name)}))
}

fn parse_proc_stat(obj: &Map<String, Value>) -> Option<Value> {
    let stat = obj.get("stat")?.as_str()?;
    let Some((_, after_open)) = stat.split_once('(') else {
        return Some(json!({"valid": false, "name": "", "ppid": 0, "start_token": ""}));
    };
    let Some((name, tail)) = after_open.rsplit_once(')') else {
        return Some(json!({"valid": false, "name": "", "ppid": 0, "start_token": ""}));
    };
    let fields: Vec<&str> = tail.split_whitespace().collect();
    let ppid = fields
        .get(1)
        .and_then(|raw| raw.parse::<i64>().ok())
        .unwrap_or(0);
    let start_token = fields.get(19).copied().unwrap_or("");
    let valid = fields
        .get(1)
        .and_then(|raw| raw.parse::<i64>().ok())
        .is_some();
    Some(json!({
        "valid": valid,
        "name": name,
        "ppid": ppid,
        "start_token": start_token,
    }))
}

fn select_anchor(obj: &Map<String, Value>) -> Option<Value> {
    let leader = obj.get("session_leader")?.as_i64()?;
    let leader_name = obj.get("leader_name")?.as_str()?;
    let launcher = obj.get("launcher_pid")?.as_i64()?;
    let ancestors = obj.get("ancestors")?.as_array()?;
    if ancestors.len() > 32 {
        return None;
    }
    if leader > 1 && !runtime_of(leader_name).is_empty() {
        return Some(json!({"anchor_pid": leader, "reason": "runtime_leader"}));
    }
    for item in ancestors {
        let row = item.as_object()?;
        let pid = row.get("pid")?.as_i64()?;
        let name = row.get("name")?.as_str()?;
        if pid <= 1 || pid == leader {
            break;
        }
        if !runtime_of(name).is_empty() {
            return Some(json!({"anchor_pid": pid, "reason": "runtime_ancestor"}));
        }
    }
    if launcher == 1 {
        return Some(json!({"anchor_pid": leader, "reason": "init_reparented_leader"}));
    }
    if launcher > 1 {
        return Some(json!({"anchor_pid": launcher, "reason": "launcher"}));
    }
    Some(json!({"anchor_pid": 0, "reason": "unavailable"}))
}

fn parse_owner_pid(owner: &Value) -> Option<i64> {
    let obj = owner.as_object()?;
    match obj.get("pid")? {
        Value::Number(n) => n.as_i64(),
        Value::String(s) => s.trim().parse::<i64>().ok(),
        _ => None,
    }
}

fn evaluate_liveness(obj: &Map<String, Value>) -> Option<Value> {
    let is_posix = obj.get("is_posix")?.as_bool()?;
    let owner = obj.get("owner")?;
    let pid_exists = obj.get("pid_exists")?.as_bool()?;
    let current_token = obj.get("current_start_token")?.as_str()?;

    let parsed_pid = parse_owner_pid(owner);
    let recorded = parsed_pid.is_some_and(|p| p >= 1);
    if !is_posix {
        return Some(json!({
            "recorded": recorded,
            "pid": if recorded { json!(parsed_pid.unwrap()) } else { Value::Null },
            "gone": true,
            "death_proven": false,
            "reason": "non_posix",
        }));
    }
    if !recorded {
        return Some(json!({
            "recorded": false,
            "pid": Value::Null,
            "gone": true,
            "death_proven": false,
            "reason": "unrecorded_owner",
        }));
    }
    let pid = parsed_pid.unwrap();
    if !pid_exists {
        return Some(json!({
            "recorded": true,
            "pid": pid,
            "gone": true,
            "death_proven": true,
            "reason": "pid_absent",
        }));
    }
    let recorded_token = match owner.as_object().and_then(|m| m.get("start_token")) {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(other) => other.to_string(),
    };
    let reused =
        !recorded_token.is_empty() && !current_token.is_empty() && recorded_token != current_token;
    let reason = if reused {
        "pid_reused"
    } else if recorded_token.is_empty() || current_token.is_empty() {
        "pid_alive_unverified_token"
    } else {
        "pid_alive_matched"
    };
    Some(json!({
        "recorded": true,
        "pid": pid,
        "gone": reused,
        "death_proven": reused,
        "reason": reason,
    }))
}

#[cfg(test)]
#[path = "watchdog_owner_policy_tests.rs"]
mod tests;
