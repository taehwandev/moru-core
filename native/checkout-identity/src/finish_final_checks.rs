//! Owner: finish final-check planning and signal folding, non-Git audit report verification, and review-validation record schema.
//! Allowed imports: serde_json and std fs/path only.
//! Forbidden imports: shells, providers, or lifecycle state writes.
//! Callers/tests: agent_finish_final_checks; test_finish_final_checks_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use serde_json::{json, Value};
use std::path::Path;

const REVIEW_VALIDATION_SCHEMA_VERSION: u64 = 3;
const ALLOWED_NON_GIT_WARNINGS: &[(&str, &str)] = &[
    (
        "environment",
        "This is not a Git repository. Change tracking is limited before automatic fixes.",
    ),
    (
        "security",
        ".gitignore is missing, so local secret files may be committed.",
    ),
];

pub(super) struct FinishFinalChecks;

impl FinishFinalChecks {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "finish-final-plan" => Self::final_plan(payload),
            "finish-final-signals" => Self::final_signals(payload),
            "finish-non-git-audit-report" => Self::non_git_audit_report(payload),
            "finish-review-validation-record" => Self::review_validation_record(payload),
            _ => None,
        }
    }

    fn final_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let non_git = obj.get("non_git")?.as_bool()?;
        let reviewed = obj.get("current_review")?.as_bool()?;
        let read_only = obj.get("read_only")?.as_bool()?;
        let intrinsic = obj.get("intrinsic")?.as_bool()?;
        let diff = if non_git {
            "non_git"
        } else if reviewed {
            "review"
        } else if read_only && intrinsic {
            "analysis"
        } else {
            "run"
        };
        // Neither a current diff review nor a non-Git workspace waives the audit.
        Some(json!({"diff": diff, "audit": !read_only}))
    }

    fn signal_row(signal: &str, gate: &str, status: &str, evidence: &str) -> Value {
        json!({
            "gate": gate,
            "signal": signal,
            "status": status,
            "evidence": evidence,
        })
    }

    fn final_signals(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 4 {
            return None;
        }
        let validate = obj.get("validate")?.as_object()?;
        let diff_check = obj.get("diff_check")?.as_object()?;
        let vibeguard = obj.get("vibeguard")?.as_object()?;
        let allow_review = match obj.get("allow_vibeguard_review")? {
            Value::Null => "",
            Value::String(s) => s.as_str(),
            _ => return None,
        };
        let val_rc = validate.get("returncode")?.as_i64()?;
        let val_reused = validate.get("reused")?.as_bool()?;
        let diff_rc = diff_check.get("returncode")?.as_i64()?;
        let diff_skipped = diff_check.get("skipped")?.as_bool()?;
        let diff_git_rc = diff_check.get("git_returncode")?.as_bool()?;
        let diff_note = diff_check.get("review_note")?.as_str()?;
        let vg_rc = vibeguard.get("returncode")?.as_i64()?;
        let vg_skipped = vibeguard.get("skipped")?.as_bool()?;
        let vg_overall = vibeguard.get("overall_status")?.as_str()?;

        let mut signals = Vec::with_capacity(3);
        let mut failures: Vec<String> = Vec::new();
        if val_rc != 0 {
            signals.push(Self::signal_row(
                "FAIL",
                "workflow validate",
                "failed",
                "non-zero exit",
            ));
            failures.push("workflow validate failed".into());
        } else if val_reused {
            signals.push(Self::signal_row(
                "SUCCESS",
                "workflow validate",
                "reused",
                "current review result",
            ));
        } else {
            signals.push(Self::signal_row(
                "SUCCESS",
                "workflow validate",
                "executed",
                "exit 0",
            ));
        }
        if diff_rc != 0 {
            signals.push(Self::signal_row(
                "FAIL",
                "diff check",
                "failed",
                "non-zero exit",
            ));
            failures.push("git diff --check failed".into());
        } else if diff_skipped || diff_git_rc {
            signals.push(Self::signal_row(
                "SUCCESS",
                "diff check",
                "review accepted",
                diff_note,
            ));
        } else {
            signals.push(Self::signal_row(
                "SUCCESS",
                "diff check",
                "executed",
                "exit 0",
            ));
        }
        if vg_skipped {
            signals.push(Self::signal_row(
                "SUCCESS",
                "VibeGuard",
                "skipped",
                vg_overall,
            ));
        } else if vg_rc != 0 {
            signals.push(Self::signal_row(
                "FAIL",
                "VibeGuard",
                "failed",
                "non-zero exit",
            ));
            failures.push("final VibeGuard audit failed".into());
        } else if vg_overall != "Ready" && allow_review.is_empty() {
            signals.push(Self::signal_row("FAIL", "VibeGuard", "blocked", vg_overall));
            failures.push("final VibeGuard is not Ready; report the state and pass --allow-vibeguard-review with a reason if the review is acceptable".into());
        } else if vg_overall != "Ready" {
            let note = if allow_review.is_empty() {
                vg_overall
            } else {
                allow_review
            };
            signals.push(Self::signal_row(
                "SUCCESS",
                "VibeGuard",
                "review accepted",
                note,
            ));
        } else {
            signals.push(Self::signal_row(
                "SUCCESS",
                "VibeGuard",
                "executed",
                vg_overall,
            ));
        }
        Some(json!({"signals": signals, "failures": failures}))
    }

    fn non_git_audit_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 2 {
            return None;
        }
        let stdout = obj.get("stdout")?.as_str()?;
        let project_resolved = obj.get("project_resolved")?.as_str()?;
        let note = Self::evaluate_non_git_report(stdout, project_resolved).unwrap_or("");
        Some(json!({"note": note}))
    }

    fn evaluate_non_git_report(stdout: &str, project_resolved: &str) -> Option<&'static str> {
        let report: Value = serde_json::from_str(stdout).ok()?;
        let root = report.get("root")?.as_str()?;
        let summary = report.get("summary")?.as_object()?;
        let findings = report.get("findings")?.as_array()?;
        let expected_root = std::fs::canonicalize(Path::new(project_resolved)).ok()?;
        let actual_root = std::fs::canonicalize(Path::new(root)).ok()?;
        if actual_root != expected_root {
            return None;
        }
        if summary.get("status")?.as_str()? != "warn" || summary.get("blocks")?.as_u64()? != 0 {
            return None;
        }
        let expected_warnings = summary.get("warnings")?.as_u64()? as usize;
        let mut warning_count = 0usize;
        for finding in findings {
            let item = finding.as_object()?;
            let severity = item.get("severity")?.as_str()?;
            if severity == "info" {
                continue;
            }
            if severity != "warn" {
                return None;
            }
            let category = item.get("category")?.as_str()?;
            let message = item.get("message")?.as_str()?;
            if !ALLOWED_NON_GIT_WARNINGS.contains(&(category, message)) {
                return None;
            }
            warning_count += 1;
        }
        if warning_count > 0 && warning_count == expected_warnings {
            Some("Full audit reported only Git tracking warnings in this non-Git directory.")
        } else {
            None
        }
    }

    fn review_validation_record(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 1 {
            return None;
        }
        let valid = Self::valid_record(obj.get("record")?);
        Some(json!({"valid": valid}))
    }

    fn valid_record(value: &Value) -> bool {
        let Some(rec) = value.as_object() else {
            return false;
        };
        let expected_keys = [
            "schema_version",
            "preflight_evidence",
            "project_git",
            "rules_git",
            "workflow_validate",
            "diff_check",
        ];
        if rec.len() != expected_keys.len() || !expected_keys.iter().all(|k| rec.contains_key(*k)) {
            return false;
        }
        if rec.get("schema_version").and_then(Value::as_u64)
            != Some(REVIEW_VALIDATION_SCHEMA_VERSION)
        {
            return false;
        }
        let Some(pf) = rec.get("preflight_evidence").and_then(Value::as_object) else {
            return false;
        };
        if pf.len() != 2
            || !pf.get("path").is_some_and(Value::is_string)
            || !pf.get("sha256").is_some_and(Value::is_string)
        {
            return false;
        }
        for key in ["project_git", "rules_git"] {
            let Some(git) = rec.get(key).and_then(Value::as_object) else {
                return false;
            };
            if git.len() != 3
                || !["head", "worktree_fingerprint", "worktree_signature"]
                    .iter()
                    .all(|k| git.contains_key(*k))
            {
                return false;
            }
        }
        let Some(wv) = rec.get("workflow_validate").and_then(Value::as_object) else {
            return false;
        };
        if wv.len() != 1 || wv.get("returncode").and_then(Value::as_i64) != Some(0) {
            return false;
        }
        let Some(dc) = rec.get("diff_check").and_then(Value::as_object) else {
            return false;
        };
        if !dc.contains_key("returncode")
            || !dc.contains_key("review_scope")
            || !dc
                .keys()
                .all(|k| matches!(k.as_str(), "returncode" | "review_scope" | "review_paths"))
            || dc.get("returncode").and_then(Value::as_i64) != Some(0)
            || !dc
                .get("review_scope")
                .and_then(Value::as_str)
                .is_some_and(|s| !s.trim().is_empty())
        {
            return false;
        }
        if let Some(paths) = dc.get("review_paths") {
            let Some(list) = paths.as_array() else {
                return false;
            };
            if list.is_empty()
                || !list
                    .iter()
                    .all(|item| item.as_str().is_some_and(|s| !s.trim().is_empty()))
            {
                return false;
            }
        }
        true
    }
}

#[test]
fn final_plan_keeps_diff_and_audit_exemptions_independent() {
    for (non_git, reviewed, read_only, intrinsic, diff) in [
        (true, true, false, false, "non_git"),
        (false, true, true, true, "review"),
        (false, true, false, false, "review"),
        (false, false, true, true, "analysis"),
        (false, false, true, false, "run"),
        (false, false, false, true, "run"),
    ] {
        let mut facts = json!({
            "non_git": non_git, "current_review": reviewed,
            "read_only": read_only, "intrinsic": intrinsic
        });
        assert_eq!(
            FinishFinalChecks::probe("finish-final-plan", &facts),
            Some(json!({"diff": diff, "audit": !read_only}))
        );
        facts["intrinsic"] = json!(1);
        assert!(FinishFinalChecks::final_plan(&facts).is_none());
    }
}
