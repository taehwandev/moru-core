//! owner: terminal shell wait outcome; allowed imports: serde_json and std;
//! forbidden imports: filesystem, process, environment and clocks;
//! callers/tests: completion_process and test_agent_shell_run_policy_native;
//! verification: focused wait tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let gone = payload.get("gone")?.as_bool()?;
    let code = payload.get("code")?;
    let default = match payload.get("state")?.as_str()? {
        "active" if gone => return Some(json!({"lost":true,"code":1})),
        "done" => 0,
        "other" => 1,
        _ => return None,
    };
    let exit = if code.is_null() {
        default
    } else {
        code.as_i64()?
    };
    Some(json!({"lost":false,"code":exit}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terminal_record_wins_over_owner_exit() {
        let mut facts = json!({"state":"other","gone":true,"code":7});
        assert_eq!(classify(&facts), Some(json!({"lost":false,"code":7})));
        facts["state"] = json!("active");
        assert_eq!(classify(&facts), Some(json!({"lost":true,"code":1})));
        facts["gone"] = json!(false);
        assert_eq!(classify(&facts), None);
    }
}
