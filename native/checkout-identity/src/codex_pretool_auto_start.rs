//! owner: Codex automatic workflow entry eligibility after a blocked call.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, environment, subprocesses, workflow writes.
//! callers/tests: completion_process, codex_pretool_gate, test_codex_pretool_policy_native.
//! verification: focused pretool tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 4 {
        return None;
    }
    let code = fields.get("code")?.as_str()?;
    let tool = fields.get("tool")?.as_str()?;
    let mutating = fields.get("mutating")?.as_bool()?;
    let publishes = fields.get("publishes")?.as_bool()?;
    let repairable = matches!(code, "workflow_entry_missing" | "read_only_run_mutation");
    let write = match tool {
        "Edit" | "Write" | "MultiEdit" | "NotebookEdit" | "ApplyPatch" | "apply_patch" => true,
        "Bash" => mutating,
        _ => false,
    };
    Some(json!({"eligible": repairable && write && !publishes}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_repairable_nonpublishing_writes() {
        let mut input = json!({"code":"workflow_entry_missing","tool":"Bash","mutating":false,"publishes":false});
        let denied = Some(json!({"eligible":false}));
        let eligible = Some(json!({"eligible":true}));
        assert_eq!(decide(&input), denied);
        input["mutating"] = json!(true);
        assert_eq!(decide(&input), eligible);
        input["publishes"] = json!(true);
        assert_eq!(decide(&input), denied);
        input["publishes"] = json!(false);
        input["tool"] = json!("apply_patch");
        input["code"] = json!("read_only_run_mutation");
        assert_eq!(decide(&input), eligible);
        input["code"] = json!("scope_violation");
        assert_eq!(decide(&input), denied);
        input["mutating"] = json!(1);
        assert_eq!(decide(&input), None);
    }
}
