//! owner: Codex PreToolUse transcript workdir selection; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_codex_exec_workdir;
//! verification: focused workdir and pretool tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let groups = payload.get("groups")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=4096).contains(&groups.len()) {
        return None;
    }
    let mut selected = None;
    let mut ambiguous = false;
    for group in groups {
        // Null means another command. Zero means a match without a directory.
        if group.is_null() {
            continue;
        }
        let id = group.as_u64()?;
        if id > groups.len() as u64 {
            return None;
        }
        if id == 0 || selected.is_some() && selected != Some(id) {
            ambiguous = true;
        }
        selected = Some(id);
    }
    Some(json!({"group": selected.filter(|_| !ambiguous)}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disagreement_cannot_be_undone_by_a_later_match() {
        let pick = |groups: Value| select(&json!({"groups":groups}));
        assert_eq!(pick(json!([null, 1, 1])), Some(json!({"group":1})));
        for groups in [json!([1, 2, 1]), json!([0, 1]), json!([null, null])] {
            assert_eq!(pick(groups), Some(json!({"group":null})));
        }
        assert_eq!(pick(json!([true, 1])), None);
    }
}
