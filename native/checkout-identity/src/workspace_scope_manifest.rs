//! owner: Workspace scope output; allowed imports: serde_json;
//! forbidden imports: filesystem, policy writes, process execution;
//! callers/tests: completion probe and agent-entry; verification: manifest parity.
use serde_json::{json, Value};

pub(super) fn compose(input: &Value) -> Option<Value> {
    let members = input.get("members")?.as_array()?;
    let modes = input.get("available_modes")?.as_array()?;
    let checkpoint = input.get("scope_checkpoint")?.as_object()?;
    if input.get("group")?.is_null() {
        let path = input.get("selected_path")?.as_str()?;
        return Some(json!({"manifest": {
            "scope_mode": "single_repo", "workspace_group": null, "matched_by": "selected_project",
            "primary_repo": path, "primary_role": null, "primary_candidates": [path],
            "members": [], "available_modes": modes, "scope_checkpoint": checkpoint
        }}));
    }
    let group = input["group"].as_str()?;
    let lead_role = input.get("lead_role")?;
    let mut lead_repo = &Value::Null;
    let mut primary = &Value::Null;
    let mut candidates = Vec::new();
    for member in members {
        let path = member.get("path")?.as_str()?;
        let role = member.get("role")?.as_str()?;
        if member.get("exists")?.as_bool()? {
            candidates.push(path);
        }
        if lead_repo.is_null() && lead_role.as_str() == Some(role) {
            lead_repo = &member["path"];
        }
        if primary.is_null() && member.get("selected")?.as_bool()? {
            primary = member;
        }
    }
    let mode = match (primary.is_null(), members.len()) {
        (true, _) => "needs_target_decision",
        (false, 1) => "single_repo",
        (false, _) => "primary_selected_checkpoint_before_expansion",
    };
    Some(json!({"manifest": {
        "scope_mode": mode, "workspace_group": group, "lead_role": lead_role,
        "lead_repo": lead_repo, "matched_by": input.get("matched_by")?.as_str()?,
        "primary_repo": primary["path"], "primary_role": primary["role"],
        "primary_candidates": candidates, "members": members, "available_modes": modes,
        "scope_checkpoint": checkpoint
    }}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_lead_is_reported_but_excluded_from_candidates() {
        let reply = compose(&json!({
            "group": "suite", "matched_by": "group_alias", "lead_role": "core",
            "members": [
                {"path": "/core", "role": "core", "exists": false, "selected": false},
                {"path": "/app", "role": "app", "exists": true, "selected": true}
            ],
            "available_modes": ["single_repo"], "scope_checkpoint": {}
        }))
        .unwrap();
        assert_eq!(reply["manifest"]["primary_repo"], "/app");
        assert_eq!(reply["manifest"]["lead_repo"], "/core");
        assert_eq!(reply["manifest"]["primary_candidates"], json!(["/app"]));
        assert_eq!(
            reply["manifest"]["scope_mode"],
            "primary_selected_checkpoint_before_expansion"
        );
    }
}
