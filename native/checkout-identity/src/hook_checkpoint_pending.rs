//! owner: Pure pending-mutation bracket transitions and parallel sibling merging for HookCheckpointPolicy.
//! allowed imports: serde_json and std::collections::HashSet.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_checkpoint_policy and hook checkpoint parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_ITEMS: usize = 512;

pub(super) struct HookCheckpointPending;

impl HookCheckpointPending {
    pub(super) fn transition(obj: &Map<String, Value>) -> Option<Value> {
        let cp_kind = obj.get("checkpoint_kind")?.as_str()?;
        let previous = obj.get("previous_pending")?;
        let mutation = obj.get("mutation")?;
        let project_unchanged = obj.get("project_unchanged")?.as_bool()?;
        let in_flight = obj.get("previous_in_flight")?.as_bool()?;
        let meta = obj.get("meta")?.as_object()?;

        let err = |rule: &str, ptr: &str| {
            Some(json!({
                "ok": false,
                "action": "error",
                "pending": Value::Null,
                "error_rule": rule,
                "error_pointer": ptr,
            }))
        };
        let tool_id = mutation
            .as_object()
            .and_then(|m| m.get("tool_use_id"))
            .and_then(Value::as_str);

        if cp_kind == "post_mutation" {
            let Some(prev_obj) = previous.as_object() else {
                if tool_id.is_some() {
                    return err("unknown_mutation_tool", "/checkpoint/mutation_pending");
                }
                return err("no_pending_mutation", "/checkpoint");
            };
            let prev_ids: Vec<String> = match prev_obj.get("tool_use_ids") {
                Some(v) => Self::str_vec(v)?,
                None => Vec::new(),
            };
            let outstanding = prev_obj
                .get("outstanding")
                .and_then(Value::as_u64)
                .unwrap_or(1);
            let tool_known = tool_id.map_or(false, |id| prev_ids.iter().any(|p| p.as_str() == id));
            if !tool_known && (tool_id.is_some() || (outstanding as usize) <= prev_ids.len()) {
                return err("unknown_mutation_tool", "/checkpoint/mutation_pending");
            }
            let mut next = prev_obj.clone();
            if next.contains_key("tool_use_ids") {
                let filtered: Vec<Value> = prev_ids
                    .into_iter()
                    .filter(|id| Some(id.as_str()) != tool_id)
                    .map(Value::String)
                    .collect();
                next.insert("tool_use_ids".into(), Value::Array(filtered));
            }
            let remaining = outstanding.saturating_sub(1);
            if remaining == 0 {
                return Some(
                    json!({"ok": true, "action": "clear", "pending": Value::Null, "error_rule": "", "error_pointer": ""}),
                );
            }
            if remaining == 1 {
                next.remove("outstanding");
            } else {
                next.insert("outstanding".into(), json!(remaining));
            }
            return Some(
                json!({"ok": true, "action": "set", "pending": Value::Object(next), "error_rule": "", "error_pointer": ""}),
            );
        }

        if cp_kind == "reconcile" {
            return Some(
                json!({"ok": true, "action": "clear", "pending": Value::Null, "error_rule": "", "error_pointer": ""}),
            );
        }
        if cp_kind != "pre_mutation" {
            return Some(
                json!({"ok": true, "action": "keep", "pending": previous.clone(), "error_rule": "", "error_pointer": ""}),
            );
        }

        if let Some(prev_obj) = previous.as_object() {
            if let Some(tid) = tool_id {
                if !tid.is_empty()
                    && prev_obj
                        .get("tool_use_ids")
                        .and_then(Value::as_array)
                        .map_or(false, |a| a.iter().any(|x| x.as_str() == Some(tid)))
                {
                    return Some(
                        json!({"ok": true, "action": "noop_duplicate", "pending": previous.clone(), "error_rule": "", "error_pointer": ""}),
                    );
                }
            }
            if let Some(mut_obj) = mutation.as_object() {
                let has_ids = tool_id.map_or(false, |t| !t.is_empty())
                    || prev_obj.contains_key("tool_use_ids");
                if has_ids || (!project_unchanged && in_flight) {
                    return Some(json!({
                        "ok": true,
                        "action": "set",
                        "pending": Self::merge_pending(prev_obj, mut_obj)?,
                        "error_rule": "",
                        "error_pointer": "",
                    }));
                }
            }
            if !project_unchanged {
                return err("mutation_already_pending", "/checkpoint/mutation_pending");
            }
        }
        let Some(mut_obj) = mutation.as_object() else {
            return err("missing_mutation", "/checkpoint/mutation_pending");
        };
        let mut created = Map::new();
        created.insert(
            "kind".into(),
            json!(mut_obj.get("kind").and_then(Value::as_str).unwrap_or("")),
        );
        created.insert(
            "paths".into(),
            Value::Array(
                mut_obj
                    .get("paths")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default(),
            ),
        );
        created.insert("project".into(), meta.get("drift_project")?.clone());
        created.insert("rules".into(), meta.get("drift_rules")?.clone());
        created.insert("started_at".into(), json!(meta.get("now_iso")?.as_str()?));
        if let Some(tid) = tool_id.filter(|t| !t.is_empty()) {
            created.insert("tool_use_ids".into(), json!([tid]));
        }
        Some(
            json!({"ok": true, "action": "set", "pending": Value::Object(created), "error_rule": "", "error_pointer": ""}),
        )
    }

    fn merge_pending(prev: &Map<String, Value>, mut_obj: &Map<String, Value>) -> Option<Value> {
        let mut seen: HashSet<String> = HashSet::new();
        let mut paths: Vec<Value> = Vec::new();
        for src in [prev.get("paths"), mut_obj.get("paths")] {
            if let Some(arr) = src.and_then(Value::as_array) {
                for item in arr {
                    let s = item.as_str()?;
                    if seen.insert(s.to_owned()) {
                        paths.push(Value::String(s.to_owned()));
                    }
                }
            }
        }
        let pk = prev.get("kind").and_then(Value::as_str).unwrap_or("");
        let mk = mut_obj.get("kind").and_then(Value::as_str).unwrap_or("");
        let merged_kind = if pk == mk { pk } else { "update" };
        let mut merged = prev.clone();
        merged.insert("kind".into(), json!(merged_kind));
        merged.insert("paths".into(), Value::Array(paths));
        let prev_out = prev.get("outstanding").and_then(Value::as_u64).unwrap_or(1);
        merged.insert("outstanding".into(), json!(prev_out + 1));
        if let Some(tid) = mut_obj
            .get("tool_use_id")
            .and_then(Value::as_str)
            .filter(|t| !t.is_empty())
        {
            let mut ids = prev
                .get("tool_use_ids")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            ids.push(Value::String(tid.to_owned()));
            merged.insert("tool_use_ids".into(), Value::Array(ids));
        }
        Some(Value::Object(merged))
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}
