//! owner: workspace member ancestor facts for the scope manifest
//! allowed imports: std paths, serde_json, DiscoveryFs, workspace_scope_manifest
//! forbidden imports: registry reads, writes, processes, network, authority policy
//! callers/tests: guarded completion probe, test_workspace_group_lead_guard
//! verification: ordered nested roots, missing members and invalid input fallback
use super::workspace_scope_manifest;
use crate::discovery_fs::DiscoveryFs;
use serde_json::{json, Value};
use std::path::{Component, Path};

pub(super) fn compose(mut input: Value) -> Option<Value> {
    input.get("group")?.as_str()?;
    let selected = match input.get("selected_path")? {
        Value::Null => None,
        value => Some(value.as_str()?),
    };
    let members = input.get("members")?.as_array()?;
    if members.len() > 128 {
        return None;
    }
    let rows = members
        .iter()
        .map(|member| facts(member, selected))
        .collect::<Option<Vec<_>>>()?;
    input["members"] = Value::Array(rows);
    workspace_scope_manifest::compose(&input)
}

fn facts(member: &Value, selected: Option<&str>) -> Option<Value> {
    let role = member.get("role")?.as_str()?;
    let raw = member.get("path")?.as_str()?;
    let start = Path::new(raw);
    if member.as_object()?.len() != 2
        || !start.is_absolute()
        || raw.contains('\0')
        || start.components().count() > 64
        || start.components().any(|part| part == Component::ParentDir)
    {
        return None;
    }
    // Keep the original path if no ancestor is a project, including absent members.
    let mut root = start;
    let mut instructions = Vec::new();
    let mut markers = Vec::new();
    for candidate in start.ancestors() {
        let (files, found) = DiscoveryFs::facts(candidate)?;
        if !files.is_empty() || !found.is_empty() {
            root = candidate;
            instructions = files;
            markers = found;
            break;
        }
    }
    let exists = DiscoveryFs::exists(root)?;
    let path = root.to_str()?;
    // Python fills the alias slot in place to preserve member field order.
    Some(json!({
        "role": role, "path": path, "aliases": [], "exists": exists,
        "instruction_files": instructions, "markers": markers, "selected": selected == Some(path)
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_project_facts_are_reused_in_scope_order() {
        let project = env!("CARGO_MANIFEST_DIR");
        let nested = Path::new(project).join("src");
        let reply = compose(json!({
            "group": "suite", "lead_role": "lib", "matched_by": "group_alias",
            "selected_path": project, "available_modes": [], "scope_checkpoint": {},
            "members": [{"role": "lib", "path": nested}, {"role": "bin", "path": project}]
        }))
        .unwrap();
        let scope = &reply["manifest"];
        assert_eq!(scope["primary_role"], "lib");
        assert_eq!(scope["primary_candidates"], json!([project, project]));
        assert!(scope["members"][0]["markers"]
            .as_array()
            .unwrap()
            .contains(&json!("Cargo.toml")));
    }

    #[test]
    fn declines_paths_outside_the_resolved_input_contract() {
        for path in ["relative", "/a/../b", "/a\0b"] {
            assert!(facts(&json!({"role": "lib", "path": path}), None).is_none());
        }
    }
}
