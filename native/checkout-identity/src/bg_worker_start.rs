//! owner: background worker start admission and initial status defaults.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, clocks, process execution and writes.
//! callers/tests: completion_process, bg_worker, test_bg_worker_policy_native.
//! verification: focused background worker tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let runtime = fields.get("runtime")?.as_str()?;
    let has_prompt = fields.get("has_prompt")?.as_bool()?;
    let once = fields.get("once")?.as_bool()?;
    if !matches!(runtime, "claude" | "codex" | "agy" | "grok") {
        return Some(json!({"error": "runtime"}));
    }
    if !has_prompt {
        return Some(json!({"error": "prompt"}));
    }
    Some(json!({
        "schema": 1, "runtime": runtime, "mode": "background", "state": "starting",
        "conversationId": null, "sessionId": null, "once": once, "turn": 1,
        "pid": null, "lastStep": "Starting", "summary": "", "finishedAt": null
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn runtime_precedes_prompt_and_flags_are_strict() {
        let mut input = json!({"runtime":"unknown", "has_prompt":false, "once":true});
        assert_eq!(plan(&input), Some(json!({"error":"runtime"})));
        input["runtime"] = json!("grok");
        assert_eq!(plan(&input), Some(json!({"error":"prompt"})));
        input["has_prompt"] = json!(true);
        let status = plan(&input).unwrap();
        assert_eq!(status["state"], "starting");
        assert_eq!(status["once"], true);
        input["once"] = json!(1);
        assert_eq!(plan(&input), None);
    }
}
