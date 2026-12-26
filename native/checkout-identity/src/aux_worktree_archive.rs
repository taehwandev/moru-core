//! owner: unique archived auxiliary owner selection;
//! allowed imports: serde_json and AuxWorktreesPolicy;
//! forbidden imports: filesystem, environment, process execution;
//! callers/tests: agent_aux_worktrees, test_agent_aux_worktrees_policy_native;
//! verification: focused auxiliary worktree tests and rustfmt.

use super::aux_worktrees_policy::AuxWorktreesPolicy;
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let owner = fields.get("owner")?.as_str()?;
    let rows = fields.get("candidates")?.as_array()?;
    if fields.len() != 2 || !(1..=256).contains(&rows.len()) {
        return None;
    }
    let mut selected = None;
    for (index, row) in rows.iter().enumerate() {
        let pair = row.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        let verdict = AuxWorktreesPolicy::probe(
            "aux-worktree-owner-policy",
            &json!({
                "kind": "provenance", "sibling_ok": true, "owner_name": owner,
                "source": pair[0], "tip": pair[1],
            }),
        )?;
        if !verdict["valid"].as_bool()? {
            return None;
        }
        if verdict["matched"].as_bool()? {
            if selected.is_some() {
                return Some(json!({"index": null}));
            }
            selected = Some(index);
        }
    }
    Some(json!({"index": selected}))
}
