//! owner: hook lifecycle probe dispatch, worker boundary, pre-repair CLI validation, and compact start effect ceiling.
//! allowed imports: serde_json, private hook_failure_policy submodule, and crate::text::Text.
//! forbidden imports: filesystem, process execution, environment, and writes.
//! callers/tests: completion_process, agent-hook, agent_hook_runtime, and hook lifecycle parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_failure_policy.rs"]
mod failure_policy;

use crate::text::Text;
use failure_policy::HookFailurePolicy;
use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 256;
const MAX_TARGET_CHARS: usize = 200;

pub(super) struct HookLifecyclePolicy;

impl HookLifecyclePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "hook-failure-policy" => HookFailurePolicy::evaluate(payload),
            "hook-worker-boundary" => Self::worker_boundary(payload),
            "hook-validate-args" => Self::validate_args(payload),
            "hook-compact-start-effects" => Self::compact_start_effects(payload),
            _ => None,
        }
    }

    fn worker_boundary(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 3 {
            return None;
        }
        let parent_ro = obj.get("parent_readonly")?.as_str()?;
        let expected = obj.get("expected_evidence")?.as_str()?;
        let actual_raw = obj.get("actual_evidence")?;
        let actual = if actual_raw.is_null() {
            None
        } else {
            Some(actual_raw.as_str()?)
        };
        if parent_ro == "1" {
            return Some(
                json!({"ok": false, "error": "reusable worker capsule cannot run lifecycle hooks that write parent evidence", "evidence": null}),
            );
        }
        if expected.is_empty() {
            return Some(json!({"ok": true, "error": "", "evidence": actual}));
        }
        if actual.is_some_and(|path| path != expected) {
            return Some(
                json!({"ok": false, "error": "worker lifecycle must use the launcher-issued isolated evidence path", "evidence": null}),
            );
        }
        Some(json!({"ok": true, "error": "", "evidence": expected}))
    }

    fn validate_args(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 12 {
            return None;
        }
        let hook = obj.get("hook")?.as_str()?;
        let (commit_ready, has_continue, has_reuse) = (
            Self::b(obj, "commit_ready")?,
            Self::b(obj, "has_continue_from")?,
            Self::b(obj, "has_reuse_inputs")?,
        );
        let (req_classified, has_ev, has_req) = (
            Self::b(obj, "request_classified")?,
            Self::b(obj, "has_classification_evidence")?,
            Self::b(obj, "has_request")?,
        );
        let (has_base, has_head, has_gate) = (
            Self::b(obj, "has_review_base")?,
            Self::b(obj, "has_review_head")?,
            Self::b(obj, "has_gate_name")?,
        );
        let mut scope = obj.get("review_scope")?.as_str()?;
        let raw_paths = obj.get("review_paths")?.as_array()?;
        if raw_paths.len() > MAX_ITEMS {
            return None;
        }
        let clean_paths: Vec<&str> = raw_paths
            .iter()
            .map(|item| item.as_str().map(Text::py_strip))
            .collect::<Option<Vec<_>>>()?
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect();
        let error: String = if commit_ready && hook != "start" {
            "--commit-ready is supported only by start --command commit".into()
        } else if hook != "start" && (has_continue || has_reuse) {
            "work continuation arguments are supported only by start".into()
        } else if hook == "start" {
            if req_classified && !has_ev {
                "start --request-classified requires --classification-evidence".into()
            } else if !has_req {
                "start requires --request with the real current request; only a delegated worker with a matching parent capsule may additionally use --request-classified".into()
            } else {
                String::new()
            }
        } else if hook == "review" {
            if !clean_paths.is_empty() && scope == "working-tree" {
                scope = "pathspec";
            }
            if matches!(scope, "pathspec" | "local-config") && clean_paths.is_empty() {
                format!(
                    "review --review-scope {} requires at least one --review-path",
                    scope
                )
            } else if scope == "commit-range" {
                if !clean_paths.is_empty() {
                    "review --review-scope commit-range does not accept --review-path".into()
                } else if !has_base || !has_head {
                    "review --review-scope commit-range requires --review-base and --review-head"
                        .into()
                } else {
                    String::new()
                }
            } else if has_base || has_head {
                "review --review-base and --review-head require --review-scope commit-range".into()
            } else {
                String::new()
            }
        } else if hook == "gate" && !has_gate {
            "gate requires --gate-name".into()
        } else {
            String::new()
        };
        Some(
            json!({"ok": error.is_empty(), "error": error, "review_scope": scope, "review_paths": clean_paths}),
        )
    }

    fn compact_start_effects(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let command = obj.get("command")?.as_str()?;
        let raw_req = Text::py_strip(obj.get("requested_effect")?.as_str()?);
        let raw_app = Text::py_strip(obj.get("approved_effect")?.as_str()?);
        let raw_target = obj.get("raw_target_summary")?.as_str()?;

        let mut target = raw_target
            .split(Text::is_py_space)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        if target.chars().count() > MAX_TARGET_CHARS {
            let cut: String = target.chars().take(MAX_TARGET_CHARS - 1).collect();
            let trimmed = match cut.rfind(' ') {
                Some(idx) if cut[..idx].chars().count() >= MAX_TARGET_CHARS / 2 => &cut[..idx],
                _ => cut.as_str(),
            };
            target = format!("{}…", trimmed.trim_end_matches([' ', ',', ';', ':', '-']));
        }
        let shortened = target != Text::py_strip(raw_target);
        let target_chars = target.chars().count();
        let route_floor = Self::route_floor(command);
        let norm_app = if raw_app.is_empty() || Self::effect_rank(raw_app)? < 2 {
            ""
        } else {
            raw_app
        };
        let mut req_eff = if raw_req.is_empty() {
            route_floor
        } else {
            Self::effect_rank(raw_req)?;
            raw_req
        };
        if raw_req.is_empty()
            && !norm_app.is_empty()
            && Self::effect_rank(norm_app)? > Self::effect_rank(req_eff)?
        {
            req_eff = norm_app;
        }
        let eff = if Self::effect_rank(req_eff)? >= Self::effect_rank(route_floor)? {
            req_eff
        } else {
            route_floor
        };
        let problem = if Self::effect_rank(eff)? >= 2 {
            if norm_app.is_empty() {
                format!(
                    "compact `{}` start reaches `{}`; pass --approved-effect only when the current request authorizes that ceiling",
                    command, eff
                )
            } else if Self::effect_rank(norm_app)? < Self::effect_rank(eff)? {
                format!(
                    "--approved-effect {} is below the effective {} ceiling",
                    norm_app, eff
                )
            } else {
                String::new()
            }
        } else if !norm_app.is_empty() {
            format!(
                "--approved-effect {} is unnecessary: an approval record is required only from `git_write` up",
                norm_app
            )
        } else {
            String::new()
        };
        Some(
            json!({"target_summary": target, "shortened": shortened, "target_chars": target_chars, "route_minimum_effect": route_floor, "normalized_approved": norm_app, "requested_effect": req_eff, "effective_effect": eff, "problem": problem}),
        )
    }

    fn effect_rank(effect: &str) -> Option<u8> {
        match effect {
            "read" => Some(0),
            "local_write" => Some(1),
            "git_write" => Some(2),
            "external_write" => Some(3),
            "destructive" => Some(4),
            _ => None,
        }
    }

    fn route_floor(command: &str) -> &'static str {
        match command {
            "ambiguity" | "analysis" | "docs-review" | "review" | "triage" | "plan"
            | "planning" => "read",
            "small-change" | "bugfix" | "build" | "code-simplify" | "docs" | "writing"
            | "editorial" | "feature" | "multi-agent" | "prd" | "product" | "refactor"
            | "retrospective" | "spec" | "task" | "test" | "webperf" | "workflow-setup" => {
                "local_write"
            }
            "cleanup" | "commit" | "git_commit" => "git_write",
            _ => "external_write",
        }
    }

    fn b(map: &Map<String, Value>, key: &str) -> Option<bool> {
        map.get(key)?.as_bool()
    }
}

#[cfg(test)]
#[path = "hook_lifecycle_policy_tests.rs"]
mod tests;
