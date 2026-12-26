//! owner: offline trace export outcome policy; allowed imports: std and serde_json;
//! forbidden imports: processes, filesystem, environment and providers;
//! callers/tests: completion_process and test_agent_behavior_trace_policy_native;
//! verification: focused trace tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 5 {
        return None;
    }
    let api = payload.get("api")?.as_bool()?;
    let code = payload.get("code")?.as_i64()?;
    let size = payload.get("size")?.as_u64()?;
    let noisy = payload.get("has_stderr")?.as_bool()?;
    let known = payload.get("known_error")?.as_bool()?;
    let action = match (api, code) {
        (_, 0) if !noisy && size <= 4 * 1024 * 1024 => "accept",
        (true, 65) if !noisy && known => "raise",
        (true, _) => "fallback",
        (false, 78) if !noisy && size == 0 => "fallback",
        _ => "reject",
    };
    Some(json!({"action": action}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_silent_cli_declines_fall_back() {
        let mut input =
            json!({"api":false,"code":78,"size":0,"has_stderr":false,"known_error":false});
        assert_eq!(classify(&input), Some(json!({"action":"fallback"})));
        input["size"] = json!(1);
        assert_eq!(classify(&input), Some(json!({"action":"reject"})));
    }
}
