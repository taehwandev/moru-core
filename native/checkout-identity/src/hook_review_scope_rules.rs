//! owner: Pure review-hook required flags, changed-path budget overrides, initial-import validation, and scope-rule dispatch for Unit #5.
//! allowed imports: serde_json and private hook_review_scope_format submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_review_hook, agent_review_reuse, and hook review parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_review_scope_format.rs"]
mod hook_review_scope_format;

use hook_review_scope_format::HookReviewScopeFormat;
use serde_json::{json, Map, Value};

const ALWAYS_REQUIRED_FLAGS: [&str; 2] = ["--code-review-evidence", "--docs-freshness-evidence"];
const GATE_REQUIRED_FLAGS: [(&str, &str); 2] = [
    ("boundary plan", "--boundary-plan-evidence"),
    ("side-effect audit", "--side-effect-audit-evidence"),
];
const MAX_ITEMS: usize = 4096;

pub(super) struct HookReviewScopeRules;

impl HookReviewScopeRules {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-review-scope-rules" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "required_flags" if obj.len() == 2 => Self::required_flags(obj),
            "budget_override" if obj.len() == 8 => Self::budget_override(obj),
            "initial_import_validate" if obj.len() == 5 => Self::initial_import_validate(obj),
            "scope_verdict" if obj.len() == 13 => HookReviewScopeFormat::scope_verdict(obj),
            "subject_and_commands" if obj.len() == 6 => {
                HookReviewScopeFormat::subject_and_commands(obj)
            }
            "format_helpers" if obj.len() == 3 => Self::format_helpers(obj),
            _ => None,
        }
    }

    fn required_flags(obj: &Map<String, Value>) -> Option<Value> {
        let arr = obj.get("route_gates")?.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        let gates: Vec<&str> = arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        let mut flags: Vec<&str> = ALWAYS_REQUIRED_FLAGS.to_vec();
        for (gate, flag) in GATE_REQUIRED_FLAGS {
            if gates.contains(&gate) {
                flags.push(flag);
            }
        }
        Some(json!({"flags": flags}))
    }

    fn budget_override(obj: &Map<String, Value>) -> Option<Value> {
        let route_command = obj.get("route_command")?.as_str()?;
        let mut max_paths = Self::strict_i64(obj.get("max_changed_paths")?)?;
        let repo_max_paths = match obj.get("repo_max_paths")? {
            Value::Null => None,
            v => Some(Self::strict_i64(v)?),
        };
        let current_limits = obj.get("current_limits")?.as_object()?;
        let cur_source = Self::strict_i64(current_limits.get("max_source_file_lines")?)?;
        let cur_func = Self::strict_i64(current_limits.get("max_function_lines")?)?;
        let cur_added = Self::strict_i64(current_limits.get("max_added_lines")?)?;
        let structure_evidence = obj.get("structure_review_evidence")?.as_str()?;
        let cached_structure_evidence = obj.get("cached_structure_evidence")?.as_str()?;

        let small_change_cap = route_command == "small-change";
        if small_change_cap {
            max_paths = max_paths.min(4);
        }

        let mut effective_structure = structure_evidence.to_string();
        if let Some(cached) = obj.get("cached_limits")?.as_object() {
            let cached_max = cached.get("max_changed_paths").and_then(Self::strict_i64);
            let cached_source = Self::limit_or_default(cached, "max_source_file_lines", 500);
            let cached_func = Self::limit_or_default(cached, "max_function_lines", 120);
            let cached_added = Self::limit_or_default(cached, "max_added_lines", 300);
            if max_paths == 25
                && matches!(cached_max, Some(v) if v > 25)
                && cached_source == Some(cur_source)
                && cached_func == Some(cur_func)
                && cached_added == Some(cur_added)
            {
                if let Some(v) = cached_max {
                    max_paths = v;
                }
            }
            if structure_evidence.trim().is_empty() && !cached_structure_evidence.trim().is_empty()
            {
                effective_structure = cached_structure_evidence.trim().to_string();
            }
        } else if !obj.get("cached_limits")?.is_null() {
            return None;
        }

        if let Some(repo_limit) = repo_max_paths {
            if !small_change_cap && max_paths == 25 {
                max_paths = repo_limit;
            }
        }

        Some(json!({
            "max_changed_paths": max_paths,
            "small_change_path_cap": small_change_cap,
            "structure_review_evidence": effective_structure,
        }))
    }

    fn initial_import_validate(obj: &Map<String, Value>) -> Option<Value> {
        let base = obj.get("base")?.as_str()?.trim();
        if base.is_empty() {
            return Some(json!({"ok": true, "enabled": false}));
        }
        let review_paths = obj.get("review_paths")?.as_array()?;
        if review_paths.len() > MAX_ITEMS || !review_paths.iter().all(Value::is_string) {
            return None;
        }
        let review_scope = obj.get("review_scope")?.as_str()?;
        if !review_paths.is_empty() || review_scope != "working-tree" {
            return Some(json!({
                "ok": false,
                "error": "initial import requires whole working-tree review",
            }));
        }
        if !Self::is_git_sha(base) {
            return Some(json!({
                "ok": false,
                "error": "initial import requires a full upstream commit SHA",
            }));
        }
        match obj.get("porcelain_entries")? {
            Value::Null => Some(json!({"ok": true, "enabled": true, "base": base})),
            Value::Array(entries) => {
                if entries.len() > MAX_ITEMS {
                    return None;
                }
                let mut non_empty = 0usize;
                for item in entries {
                    let entry = item.as_str()?;
                    if entry.is_empty() {
                        continue;
                    }
                    non_empty += 1;
                    if !entry.starts_with("A  ") {
                        return Some(json!({
                            "ok": false,
                            "error": "initial import requires all paths staged with no unstaged or untracked paths",
                        }));
                    }
                }
                if non_empty == 0 {
                    return Some(json!({
                        "ok": false,
                        "error": "initial import requires all paths staged with no unstaged or untracked paths",
                    }));
                }
                Some(json!({"ok": true, "enabled": true, "base": base}))
            }
            _ => None,
        }
    }

    fn format_helpers(obj: &Map<String, Value>) -> Option<Value> {
        let subkind = obj.get("subkind")?.as_str()?;
        let data = obj.get("data")?.as_object()?;
        match subkind {
            "prerequisite_details" if data.len() == 1 => {
                let failures = Self::str_list(data.get("failures")?)?;
                let mut details: Vec<String> = failures
                    .iter()
                    .map(|f| format!("review prerequisite: {f}"))
                    .collect();
                details.push(
                    "review did not start: record or correct the missing prerequisite gate evidence, then rerun the same review hook without a repair cycle".to_string(),
                );
                Some(json!({"details": details}))
            }
            "scope_invocation_details" if data.len() == 5 => {
                let failure = data.get("failure")?.as_str()?;
                let review_scope = data.get("review_scope")?.as_str()?;
                let count = Self::strict_i64(data.get("changed_path_count")?)?;
                let small_cap = data.get("small_change_cap")?.as_bool()?;
                let limit = Self::strict_i64(data.get("limit")?)?;
                Some(json!({
                    "details": HookReviewScopeFormat::scope_invocation_details_vec(
                        failure,
                        review_scope,
                        count,
                        small_cap,
                        limit,
                    ),
                }))
            }
            "vibeguard_failure" if data.len() == 2 => {
                let overall = data.get("overall")?.as_str()?;
                let allow_reason = data.get("allow_reason")?.as_str()?;
                let failure = if overall == "Ready" || !allow_reason.trim().is_empty() {
                    String::new()
                } else {
                    format!("VibeGuard overall is {overall}")
                };
                Some(json!({"failure": failure}))
            }
            "review_outcome_failures" if data.len() == 1 => {
                let normalized = data.get("outcome")?.as_str()?.trim().to_ascii_lowercase();
                let failures = match normalized.as_str() {
                    "pass" => Vec::new(),
                    "findings" => vec!["review outcome reports unresolved findings"],
                    _ => vec!["review outcome is required and must be pass or findings"],
                };
                Some(json!({"failures": failures}))
            }
            "format_checked_paths" if data.len() == 1 => {
                let paths = Self::str_list(data.get("paths")?)?;
                let formatted = if paths.is_empty() {
                    "none".to_string()
                } else {
                    let visible = &paths[..paths.len().min(8)];
                    let mut out = visible.join(", ");
                    if paths.len() > visible.len() {
                        out.push_str(&format!(" ... (+{} more)", paths.len() - visible.len()));
                    }
                    out
                };
                Some(json!({"formatted": formatted}))
            }
            _ => None,
        }
    }

    pub(super) fn str_list<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
        let arr = value.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter().map(Value::as_str).collect()
    }

    pub(super) fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }

    fn limit_or_default(map: &Map<String, Value>, key: &str, default: i64) -> Option<i64> {
        match map.get(key) {
            None => Some(default),
            Some(v) => Self::strict_i64(v),
        }
    }

    fn is_git_sha(text: &str) -> bool {
        matches!(text.len(), 40 | 64)
            && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }
}

#[cfg(test)]
#[path = "hook_review_scope_rules_tests.rs"]
mod tests;
