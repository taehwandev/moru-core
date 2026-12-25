//! owner: Closed-schema validator for repo-declared worktree-policy.json payloads.
//! allowed imports: serde_json and std::collections::HashSet.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: pretool_worktree_policy and PreToolUse worktree policy parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub(super) struct PretoolWorktreeSchema;

impl PretoolWorktreeSchema {
    pub(super) fn validate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 1 {
            return None;
        }
        let policy = obj.get("policy")?;
        let Some(map) = policy.as_object() else {
            return Some(json!({"valid": false, "needs_regex_check": false}));
        };
        let invalid = Some(json!({"valid": false, "needs_regex_check": false}));
        let required = [
            "schema_version",
            "require_linked_worktree",
            "protected_branches",
        ];
        if !required.iter().all(|k| map.contains_key(*k)) {
            return invalid;
        }
        if !map.keys().all(|k| {
            matches!(
                k.as_str(),
                "schema_version"
                    | "require_linked_worktree"
                    | "protected_branches"
                    | "publication_commands"
                    | "require_workflow_entry"
                    | "require_ticketed_product_branch"
                    | "ticket_key_pattern"
                    | "product_path_prefixes"
                    | "product_file_names"
                    | "product_suffixes"
                    | "route_docs"
            )
        }) {
            return invalid;
        }
        match map.get("schema_version") {
            Some(Value::Number(n)) if n.as_i64() == Some(1) => {}
            Some(Value::Bool(_)) => return None,
            Some(Value::Number(n)) if n.as_f64() == Some(1.0) => return None,
            _ => return invalid,
        }
        let Some(require_linked) = map.get("require_linked_worktree").and_then(Value::as_bool)
        else {
            return invalid;
        };
        let Some(branches) = map.get("protected_branches").and_then(Value::as_array) else {
            return invalid;
        };
        if (branches.is_empty() && require_linked)
            || !branches
                .iter()
                .all(|b| b.as_str().map_or(false, |s| !s.trim().is_empty()))
        {
            return invalid;
        }
        for flag in ["require_workflow_entry", "require_ticketed_product_branch"] {
            if let Some(v) = map.get(flag) {
                if !v.is_boolean() {
                    return invalid;
                }
            }
        }
        if !Self::publication_commands_valid(map) || !Self::route_docs_valid(map) {
            return invalid;
        }
        let (ticket_ok, needs_regex_check) = Self::ticket_policy_valid(map);
        if !ticket_ok {
            return invalid;
        }
        Some(json!({"valid": true, "needs_regex_check": needs_regex_check}))
    }

    fn publication_commands_valid(map: &Map<String, Value>) -> bool {
        let Some(val) = map.get("publication_commands") else {
            return true;
        };
        let Some(rules) = val.as_array() else {
            return false;
        };
        if rules.len() > 16 {
            return false;
        }
        let mut prefixes: HashSet<Vec<String>> = HashSet::new();
        for rule in rules {
            let Some(obj) = rule.as_object() else {
                return false;
            };
            if obj.len() != 2
                || !obj.contains_key("argv_prefix")
                || !obj.get("publishes").map_or(false, Value::is_boolean)
            {
                return false;
            }
            let Some(arr) = obj.get("argv_prefix").and_then(Value::as_array) else {
                return false;
            };
            if !(2..=12).contains(&arr.len()) {
                return false;
            }
            let mut prefix = Vec::with_capacity(arr.len());
            for item in arr {
                let Some(tok) = item.as_str() else {
                    return false;
                };
                if tok.is_empty() || tok.chars().count() > 512 {
                    return false;
                }
                prefix.push(tok.to_owned());
            }
            if !prefixes.insert(prefix) {
                return false;
            }
        }
        true
    }

    fn route_docs_valid(map: &Map<String, Value>) -> bool {
        let Some(val) = map.get("route_docs") else {
            return true;
        };
        let Some(routes) = val.as_object() else {
            return false;
        };
        if routes.len() > 16 {
            return false;
        }
        for (command, paths_val) in routes {
            let bytes = command.as_bytes();
            if !(1..=40).contains(&bytes.len())
                || !bytes[0].is_ascii_lowercase()
                || !bytes[1..].iter().all(|&b| {
                    b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-'
                })
            {
                return false;
            }
            let Some(paths) = paths_val.as_array() else {
                return false;
            };
            if !(1..=8).contains(&paths.len()) {
                return false;
            }
            let mut seen: HashSet<&str> = HashSet::new();
            for item in paths {
                let Some(path) = item.as_str() else {
                    return false;
                };
                if path.is_empty()
                    || path.chars().count() > 512
                    || path.starts_with('/')
                    || path.split('/').any(|part| part == "..")
                    || !seen.insert(path)
                {
                    return false;
                }
            }
        }
        true
    }

    fn ticket_policy_valid(map: &Map<String, Value>) -> (bool, bool) {
        let keys = [
            "ticket_key_pattern",
            "product_path_prefixes",
            "product_file_names",
            "product_suffixes",
        ];
        if map.get("require_ticketed_product_branch") != Some(&Value::Bool(true)) {
            return (!keys.iter().any(|k| map.contains_key(*k)), false);
        }
        let Some(pattern) = map.get("ticket_key_pattern").and_then(Value::as_str) else {
            return (false, false);
        };
        if pattern.trim().is_empty() {
            return (false, false);
        }
        for key in &keys[1..] {
            let Some(arr) = map.get(*key).and_then(Value::as_array) else {
                return (false, false);
            };
            if arr.is_empty()
                || !arr
                    .iter()
                    .all(|v| v.as_str().map_or(false, |s| !s.trim().is_empty()))
            {
                return (false, false);
            }
        }
        (true, true)
    }
}
