//! owner: Private worktree and review-snapshot stability classification helpers for hook_review_attestation_projection.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_review_attestation_projection and hook review parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 4096;

pub(super) struct HookReviewStabilityPolicy;

impl HookReviewStabilityPolicy {
    pub(super) fn verify_subject_scope(obj: &Map<String, Value>) -> Option<Value> {
        let subject = obj.get("subject")?.as_object()?;
        let scope = obj.get("scope")?.as_str()?;
        let paths = Self::str_list(obj.get("paths")?)?;
        let count = Self::strict_i64(obj.get("changed_path_count")?)?;
        let kind = subject.get("kind").and_then(Value::as_str).unwrap_or("");
        match kind {
            "commit-range" => {
                let base_sha = subject.get("base_sha")?.as_str()?;
                let head_sha = subject.get("head_sha")?.as_str()?;
                let expected_scope = format!("commit-range: {base_sha}..{head_sha}");
                if scope != expected_scope {
                    return Some(json!({
                        "ok": false,
                        "error": "review attestation commit range scope does not match its SHAs",
                    }));
                }
                let committed = Self::str_list(obj.get("committed_paths")?)?;
                if paths != committed || count != committed.len() as i64 {
                    return Some(json!({
                        "ok": false,
                        "error": "review attestation commit range paths do not match the exact Git diff",
                    }));
                }
                Some(json!({"ok": true}))
            }
            "local-config" => {
                let expected_scope = format!("local-config: {}", paths.join(", "));
                if scope != expected_scope {
                    return Some(json!({
                        "ok": false,
                        "error": "review attestation local config scope does not match its paths",
                    }));
                }
                let current_subject = obj.get("current_subject")?.as_object()?;
                if subject != current_subject || count != paths.len() as i64 {
                    return Some(json!({
                        "ok": false,
                        "error": "review attestation local config subject does not match current file bytes",
                    }));
                }
                Some(json!({"ok": true}))
            }
            _ => Some(json!({"ok": true})),
        }
    }
    pub(super) fn worktree_stability(obj: &Map<String, Value>) -> Option<Value> {
        let subject_kind = obj.get("subject_kind")?.as_str()?;
        let status_after_rc = Self::strict_i64(obj.get("status_after_rc")?)?;
        let status_after_review_only = obj.get("status_after_review_only")?.as_bool()?;
        let full_after_rc = Self::strict_i64(obj.get("full_status_after_rc")?)?;
        let full_after_review_only = obj.get("full_status_after_review_only")?.as_bool()?;
        let subject_changed = obj.get("subject_changed")?.as_bool()?;
        let paths_changed = obj.get("paths_changed")?.as_bool()?;
        let full_changed = obj.get("full_changed")?.as_bool()?;

        let mut failures: Vec<&'static str> = Vec::new();
        match subject_kind {
            "local-config" => {
                if full_after_rc != 0 {
                    failures.push("git status failed");
                } else if subject_changed {
                    failures
                        .push("reviewed local config changed while the review hook was running");
                } else if full_changed {
                    failures.push(
                        "review hook changed files outside the local config scope; review hooks must stay read-only",
                    );
                }
            }
            "commit-range" => {
                if full_after_rc != 0 {
                    failures.push("git status failed");
                } else if paths_changed {
                    failures
                        .push("reviewed commit range changed while the review hook was running");
                } else if full_changed {
                    failures
                        .push("review hook changed the worktree; review hooks must stay read-only");
                }
            }
            _ => {
                if status_after_rc != 0 && !status_after_review_only {
                    failures.push("git status failed");
                } else if full_after_rc != 0 && !full_after_review_only {
                    failures.push("git status failed");
                } else if paths_changed {
                    failures
                        .push("review hook changed the worktree; review hooks must stay read-only");
                } else if full_changed {
                    failures.push(
                        "review hook changed files outside the review pathspec; review hooks must stay read-only",
                    );
                }
            }
        }
        Some(json!({"failures": failures}))
    }

    pub(super) fn snapshot_stability(obj: &Map<String, Value>) -> Option<Value> {
        let before = obj.get("before")?.as_object()?;
        let after = match obj.get("after")? {
            Value::Null => None,
            Value::Object(map) => Some(map),
            _ => return None,
        };
        let capture_failure = match obj.get("capture_failure")? {
            Value::Null => None,
            Value::Object(map) => Some(map),
            _ => return None,
        };

        if let Some(after_map) = after {
            if before == after_map {
                return Some(json!({"stable": true}));
            }
        }

        let mut changed_fields: Vec<String> = match after {
            Some(after_map) => before
                .iter()
                .filter(|(k, v)| after_map.get(*k) != Some(*v))
                .map(|(k, _)| k.clone())
                .collect(),
            None => Vec::new(),
        };
        changed_fields.sort();

        let mut stability = Map::new();
        stability.insert("status".to_string(), json!("FAIL"));
        stability.insert("snapshot_available".to_string(), json!(after.is_some()));
        stability.insert("changed_fields".to_string(), json!(changed_fields));

        let failure = if after.is_none() {
            if let Some(cause) = capture_failure {
                stability.insert("cause".to_string(), Value::Object(cause.clone()));
            }
            let suffix = Self::snapshot_failure_suffix(capture_failure)?;
            format!(
                "review snapshot unavailable after checks; byte stability cannot be verified{suffix}"
            )
        } else {
            let joined = changed_fields.join(", ");
            format!(
                "reviewed bytes changed while the review hook was running (changed fields: {joined})"
            )
        };
        Some(json!({
            "stable": false,
            "review_snapshot_stability": Value::Object(stability),
            "failure": failure,
        }))
    }

    fn snapshot_failure_suffix(cause: Option<&Map<String, Value>>) -> Option<String> {
        let Some(map) = cause else {
            return Some(String::new());
        };
        let kind = map.get("kind")?.as_str()?;
        match kind {
            "git_read_failed" => {
                let op = map.get("operation")?.as_str()?;
                let rc = Self::strict_i64(map.get("returncode")?)?;
                Some(format!(" (local Git {op} exited {rc})"))
            }
            "filesystem_read_failed" => {
                let errno = Self::strict_i64(map.get("errno")?)?;
                Some(format!(" (filesystem read failed with errno {errno})"))
            }
            _ => {
                let exc = map.get("exception_type")?.as_str()?;
                Some(format!(" (invalid snapshot state: {exc})"))
            }
        }
    }

    fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }

    fn str_list<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
        let arr = value.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter().map(Value::as_str).collect()
    }
}
