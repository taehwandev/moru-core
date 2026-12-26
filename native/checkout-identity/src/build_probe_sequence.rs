//! owner: pre-publication probe sequence; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: completion_process and test_build_native_runtime_policy_native;
//! verification: rustfmt and mocked planning tests.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    let mut steps = Vec::new();
    for (key, width) in [("checkout_probe_argv", 1), ("launcher_probe_argv", 3)] {
        let argv = payload.get(key)?.as_array()?;
        if argv.len() != width {
            return None;
        }
        for arg in argv {
            let text = arg.as_str()?;
            if text.is_empty() || text.contains('\0') {
                return None;
            }
        }
        steps.push(json!({"argv": argv, "timeout": 5}));
    }
    Some(json!({"steps": steps}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checkout_precedes_launcher_and_partial_plans_decline() {
        let mut payload = json!({
            "launcher_probe_argv": ["launcher", "path with spaces", "checkout-identity"],
            "checkout_probe_argv": ["checkout"]
        });
        let reply = plan(&payload).unwrap();
        assert_eq!(reply["steps"][0]["argv"], json!(["checkout"]));
        assert_eq!(reply["steps"][1]["timeout"], 5);
        payload["launcher_probe_argv"] = json!(["launcher"]);
        assert!(plan(&payload).is_none());
    }
}
