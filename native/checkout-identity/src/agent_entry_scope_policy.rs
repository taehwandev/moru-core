//! owner: AgentEntryScopePolicy; allowed imports: crate::discovery_candidates, crate::python_text, crate::statusline, serde_json, std::collections;
//! forbidden imports: filesystem, process, environment, clocks, or registry I/O;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_workspace_scope.py, scripts/agent_workspace_registry.py, agent_entry_scope_policy_tests.rs, tests/test_agent_entry_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use crate::{discovery_candidates::Candidates, python_text::PythonText, statusline::Renderer};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_GROUPS: usize = 128;

pub(super) struct AgentEntryScopePolicy;

impl AgentEntryScopePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "score_workspace_group_members" => score_workspace_group_members(obj),
            "normalize_workspace_groups" => normalize_workspace_groups(obj),
            _ => None,
        }
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn unique_strings(items: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for item in items {
        if seen.insert(item.clone()) {
            out.push(item);
        }
    }
    out
}

fn score_workspace_group_members(obj: &Map<String, Value>) -> Option<Value> {
    let request_lc = obj.get("request_lc")?.as_str()?;
    let groups = obj.get("groups")?.as_array()?;
    if groups.len() > MAX_GROUPS {
        return None;
    }
    let selector = Renderer::strip(request_lc);
    let mut additions: Vec<Value> = Vec::new();

    for group_val in groups {
        let group = group_val.as_object()?;
        let g_aliases = str_vec(group.get("group_aliases")?)?;
        let members = group.get("members")?.as_array()?;
        let mut group_alias_set: HashSet<String> = HashSet::new();
        let mut group_matched = false;
        for alias in &g_aliases {
            let trimmed = Renderer::strip(alias);
            if !trimmed.is_empty() {
                group_alias_set.insert(PythonText::lowercase(trimmed));
            }
            if !group_matched && Candidates::matches(alias, request_lc, true)? {
                group_matched = true;
            }
        }
        for member_val in members {
            let member = member_val.as_object()?;
            let path = member.get("path")?.as_str()?;
            let aliases = str_vec(member.get("aliases")?)?;
            let mut member_matched = false;
            for alias in &aliases {
                let norm = PythonText::lowercase(Renderer::strip(alias));
                if group_alias_set.contains(&norm) {
                    continue;
                }
                let allow_generic = group_matched || norm == selector;
                if Candidates::matches(alias, request_lc, allow_generic)? {
                    member_matched = true;
                    break;
                }
            }
            if !group_matched && !member_matched {
                continue;
            }
            let base_score = if member_matched { 120 } else { 35 };
            let reason = if member_matched {
                "workspace group member alias matched request"
            } else {
                "workspace group alias matched request"
            };
            let merged_aliases = unique_strings(
                g_aliases
                    .iter()
                    .chain(aliases.iter())
                    .map(|s| (*s).to_string()),
            );
            additions.push(json!({
                "path": path,
                "base_score": base_score,
                "reason": reason,
                "source": "workspace_group",
                "aliases": merged_aliases,
            }));
        }
    }
    Some(json!({"additions": additions}))
}

fn non_empty_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some((!s.is_empty()).then_some(s.as_str())),
        _ => None,
    }
}

fn string_list_from_field(obj: &Map<String, Value>, key: &str) -> Vec<String> {
    let Some(items) = obj.get(key).and_then(Value::as_array) else {
        return Vec::new();
    };
    items
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_string)
        .collect()
}

fn normalize_workspace_groups(obj: &Map<String, Value>) -> Option<Value> {
    let Some(raw_groups) = obj.get("raw_groups").and_then(Value::as_array) else {
        return Some(json!({"groups": []}));
    };
    if raw_groups.len() > MAX_GROUPS {
        return None;
    }
    let mut normalized: Vec<Value> = Vec::new();
    for group_val in raw_groups {
        let Some(group) = group_val.as_object() else {
            continue;
        };
        if group.get("disabled") == Some(&Value::Bool(true)) {
            continue;
        }
        let name_val = non_empty_str(group, "name")?;
        let id_val = non_empty_str(group, "id")?;
        let g_name = name_val.or(id_val).unwrap_or("workspace").to_string();
        let mut g_alias_src = vec![g_name.clone()];
        g_alias_src.extend(string_list_from_field(group, "aliases"));
        let g_aliases = unique_strings(g_alias_src);

        let mut active_members: Vec<Value> = Vec::new();
        if let Some(raw_members) = group.get("members").and_then(Value::as_array) {
            let mut active_idx = 0usize;
            for mem_val in raw_members {
                let Some(member) = mem_val.as_object() else {
                    continue;
                };
                if member.get("disabled") == Some(&Value::Bool(true)) {
                    continue;
                }
                let role = match (
                    member
                        .get("role")
                        .and_then(Value::as_str)
                        .filter(|s| !s.is_empty()),
                    member
                        .get("name")
                        .and_then(Value::as_str)
                        .filter(|s| !s.is_empty()),
                ) {
                    (Some(r), _) => r.to_string(),
                    (None, Some(n)) => n.to_string(),
                    (None, None) => format!("member_{}", active_idx + 1),
                };
                let raw_root = member
                    .get("root")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .or_else(|| {
                        member
                            .get("path")
                            .and_then(Value::as_str)
                            .filter(|s| !s.is_empty())
                    });
                let explicit_role = member
                    .get("role")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .or_else(|| {
                        member
                            .get("name")
                            .and_then(Value::as_str)
                            .filter(|s| !s.is_empty())
                    });
                let mut m_alias_src = Vec::new();
                if let Some(r) = explicit_role {
                    m_alias_src.push(r.to_string());
                }
                m_alias_src.extend(string_list_from_field(member, "aliases"));
                active_members.push(json!({
                    "role": role,
                    "raw_root": raw_root,
                    "aliases": unique_strings(m_alias_src),
                }));
                active_idx += 1;
            }
        }
        normalized.push(json!({
            "name": g_name,
            "aliases": g_aliases,
            "members": active_members,
        }));
    }
    Some(json!({"groups": normalized}))
}

#[cfg(test)]
#[path = "agent_entry_scope_policy_tests.rs"]
mod tests;
