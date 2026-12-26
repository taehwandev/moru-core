//! owner: Private scope verdict classification, command assembly, and refusal formatting helpers for hook_review_scope_rules.
//! allowed imports: serde_json and super::HookReviewScopeRules.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_review_scope_rules and hook review parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use super::HookReviewScopeRules;
use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 4096;

pub(super) struct HookReviewScopeFormat;

impl HookReviewScopeFormat {
    pub(super) fn scope_verdict(obj: &Map<String, Value>) -> Option<Value> {
        let review_scope = obj.get("review_scope")?.as_str()?;
        let raw_scope = obj.get("raw_review_scope")?.as_str()?;
        let no_change_verified = obj.get("no_change_verified")?.as_bool()?;
        let status_rc = HookReviewScopeRules::strict_i64(obj.get("status_before_rc")?)?;
        let status_review_only = obj.get("status_before_review_only")?.as_bool()?;
        let full_rc = HookReviewScopeRules::strict_i64(obj.get("full_status_before_rc")?)?;
        let full_review_only = obj.get("full_status_before_review_only")?.as_bool()?;
        let status_line_count = HookReviewScopeRules::strict_i64(obj.get("status_line_count")?)?;
        let empty_expected = obj.get("empty_scope_expected")?.as_bool()?;
        let countable = HookReviewScopeRules::strict_i64(obj.get("countable_changed_path_count")?)?;
        let max_changed_paths = HookReviewScopeRules::strict_i64(obj.get("max_changed_paths")?)?;
        let small_change_cap = obj.get("small_change_path_cap")?.as_bool()?;
        if status_line_count < 0 || countable < 0 || max_changed_paths < 0 {
            return None;
        }
        if review_scope == "no-change" {
            if no_change_verified {
                return Some(json!({"verdict": "no_change_accepted"}));
            }
            return Some(json!({
                "verdict": "no_change_refused",
                "details": [
                    "no-change review requires clean start and current Git status, unchanged HEAD, and no recorded mutations"
                ],
            }));
        }
        if (status_rc != 0 && !status_review_only) || (full_rc != 0 && !full_review_only) {
            return Some(json!({"verdict": "git_status_failed", "failure": "git status failed"}));
        }
        if raw_scope == "repo-hygiene" && status_line_count > 0 {
            return Some(json!({
                "verdict": "repo_hygiene_dirty",
                "scope_failure": "repo-hygiene requires a clean checkout",
                "details": [
                    "review scope: repo-hygiene",
                    "repo-hygiene requires a clean checkout; no source review was started",
                    "For state-only cleanup use start --command cleanup and verify the exact post-state; for source changes use pathspec with the owned paths or an exact commit-range.",
                    "Preserve unrelated changes; this refusal does not authorize cleaning the checkout.",
                    "review did not start; no failed lifecycle checkpoint or repair-verify is required",
                ],
            }));
        }
        if status_line_count == 0 && !status_review_only && !empty_expected {
            return Some(json!({"verdict": "empty_scope"}));
        }
        if status_line_count == 0 && !status_review_only {
            return Some(json!({"verdict": "clean_scope_accepted"}));
        }
        if countable > max_changed_paths {
            let scope_failure = format!(
                "review scope has {countable} changed paths; limit is {max_changed_paths}; split the change or run a smaller review scope"
            );
            let details = Self::scope_invocation_details_vec(
                &scope_failure,
                review_scope,
                countable,
                small_change_cap,
                max_changed_paths,
            );
            return Some(json!({
                "verdict": "over_budget",
                "scope_failure": scope_failure,
                "details": details,
            }));
        }
        Some(json!({"verdict": "ok"}))
    }

    pub(super) fn subject_and_commands(obj: &Map<String, Value>) -> Option<Value> {
        let raw_scope = obj.get("raw_review_scope")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let paths = Self::str_list(obj.get("review_paths")?)?;
        let base_vibeguard = Self::str_list(obj.get("base_vibeguard_command")?)?;
        let subject = obj.get("review_subject")?.as_object()?;
        let kind = subject.get("kind").and_then(Value::as_str).unwrap_or("");
        let (subject_record, scope_label, struct_paths, struct_commits, diff_cmd) = match kind {
            "local-config" => {
                let files = subject
                    .get("files")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let label = format!("local-config: {}", paths.join(", "));
                let diff = if paths.is_empty() {
                    vec!["git".to_string(), "diff".to_string(), "--check".to_string()]
                } else {
                    let mut cmd = vec![
                        "git".to_string(),
                        "diff".to_string(),
                        "--check".to_string(),
                        "--".to_string(),
                    ];
                    cmd.extend(paths.iter().map(|s| (*s).to_string()));
                    cmd
                };
                (
                    json!({"kind": "local-config", "files": files}),
                    label,
                    Value::Array(paths.iter().map(|p| json!(p)).collect()),
                    Value::Null,
                    diff,
                )
            }
            "commit-range" => {
                let base_sha = subject.get("base_sha")?.as_str()?;
                let head_sha = subject.get("head_sha")?.as_str()?;
                let integration_only = subject
                    .get("integration_only")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                let has_integrated = subject.get("integrated_paths").is_some_and(|v| match v {
                    Value::Array(items) => !items.is_empty(),
                    Value::Bool(flag) => *flag,
                    _ => false,
                });
                let (c_base, c_head) = if integration_only {
                    (head_sha, head_sha)
                } else {
                    (base_sha, head_sha)
                };
                let mut diff = vec![
                    "git".to_string(),
                    "diff".to_string(),
                    "--check".to_string(),
                    c_base.to_string(),
                    c_head.to_string(),
                    "--".to_string(),
                ];
                if has_integrated {
                    diff.extend(paths.iter().map(|s| (*s).to_string()));
                }
                let s_paths = if has_integrated {
                    Value::Array(paths.iter().map(|p| json!(p)).collect())
                } else {
                    Value::Null
                };
                (
                    json!({"kind": "commit-range", "base_sha": base_sha, "head_sha": head_sha}),
                    format!("commit-range: {base_sha}..{head_sha}"),
                    s_paths,
                    json!([c_base, c_head]),
                    diff,
                )
            }
            _ => {
                let label = if paths.is_empty() {
                    raw_scope.to_string()
                } else {
                    format!("pathspec: {}", paths.join(", "))
                };
                let mut diff = vec!["git".to_string(), "diff".to_string(), "--check".to_string()];
                if !paths.is_empty() {
                    diff.push("--".to_string());
                    diff.extend(paths.iter().map(|s| (*s).to_string()));
                }
                (
                    json!({"kind": "working-tree"}),
                    label,
                    Value::Array(paths.iter().map(|p| json!(p)).collect()),
                    Value::Null,
                    diff,
                )
            }
        };
        let mut local_cmd = vec!["local-config-byte-snapshot".to_string()];
        local_cmd.extend(paths.iter().map(|s| (*s).to_string()));
        let vg_help = if base_vibeguard.len() >= 3
            && base_vibeguard[0] == "npx"
            && base_vibeguard[1] == "--yes"
        {
            vec![
                base_vibeguard[0].to_string(),
                base_vibeguard[1].to_string(),
                base_vibeguard[2].to_string(),
                "--help".to_string(),
            ]
        } else if let Some(first) = base_vibeguard.first() {
            vec![(*first).to_string(), "--help".to_string()]
        } else {
            Vec::new()
        };
        Some(json!({
            "subject_record": subject_record,
            "scope_label": scope_label,
            "structure_review_paths": struct_paths,
            "structure_review_commits": struct_commits,
            "diff_check_command": diff_cmd,
            "local_config_diff_check": {
                "command": local_cmd,
                "cwd": project,
                "returncode": 0,
                "stdout": "",
                "stderr": "",
                "skipped": true,
                "review_note": "Git-ignored local config integrity is enforced by attestation hashes",
            },
            "vibeguard_help_command": vg_help,
        }))
    }

    pub(super) fn scope_invocation_details_vec(
        failure: &str,
        review_scope: &str,
        changed_path_count: i64,
        small_change_cap: bool,
        limit: i64,
    ) -> Vec<String> {
        let hint = if small_change_cap {
            format!(
                "review did not start: this run's small-change route allows at most {limit} changed paths and --max-changed-paths cannot raise it above 4; narrow the review pathspec, or start a run on a route sized for the change (for example --command feature) and review there; keep every requested path and continue, do not drop work or stop to ask"
            )
        } else {
            format!(
                "review did not start: narrow the review pathspec or rerun with --max-changed-paths {changed_path_count} after confirming the change is one cohesive scope"
            )
        };
        vec![
            format!("review scope: {review_scope}"),
            format!("review invocation: {failure}"),
            hint,
        ]
    }

    fn str_list<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
        let arr = value.as_array()?;
        if arr.len() > MAX_ITEMS {
            return None;
        }
        arr.iter().map(Value::as_str).collect()
    }
}
