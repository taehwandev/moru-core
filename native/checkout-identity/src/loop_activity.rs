//! owner: persisted loop activity; allowed imports: serde_json;
//! forbidden imports: filesystem and process; callers/tests: completion_process,
//! test_agent_loop_contract; verification: loop contract tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn project(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let status = payload.get("status")?.as_str()?;
    let inflight = payload.get("inflight")?.as_bool()?;
    let attempt = payload.get("attempt")?.as_bool()?;
    let requires_attempt = match status {
        "attempting" | "evaluated" => true,
        "ready" | "checking" | "paused" | "succeeded" | "exhausted" | "cancelled" => false,
        _ => return None,
    };
    let outcome = if (status == "checking") != inflight {
        "process"
    } else if requires_attempt && !attempt {
        "attempt"
    } else {
        "ok"
    };
    Some(json!({"outcome": outcome}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn process_error_precedes_missing_attempt() {
        let mut input = json!({"status":"evaluated","attempt":false,"inflight":true});
        assert_eq!(project(&input), Some(json!({"outcome":"process"})));
        input["inflight"] = json!(false);
        assert_eq!(project(&input), Some(json!({"outcome":"attempt"})));
        input["attempt"] = json!(true);
        assert_eq!(project(&input), Some(json!({"outcome":"ok"})));
        input["attempt"] = json!(1);
        assert_eq!(project(&input), None);
    }
}
