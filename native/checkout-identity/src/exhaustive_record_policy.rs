//! owner: exhaustive request classification, manifest reconciliation, completion/stop reporting, and record target/status policy.
//! allowed imports: serde_json, std::collections::BTreeSet, and crate::python_text::PythonText.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_exhaustive_scope, agent_exhaustive_record, exhaustive_record_policy_tests, and test_agent_exhaustive_record_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const MAX_ENTRIES: usize = 4_096;
const EXHAUSTIVE_KEYWORDS: &[&str] = &[
    "전부",
    "모두",
    "싹다",
    "싹 다",
    "끝까지",
    "나머지",
    "전체",
    "all ",
    "every ",
    "to the end",
];
const ROUTE_TOKENS: &[&str] = &["페이지", "화면", "라우트", "page", "route", "screen"];

pub(super) struct ExhaustiveRecordPolicy;

impl ExhaustiveRecordPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "exhaustive-request-classify" => Self::request_classify(payload),
            "exhaustive-reconcile-manifest" => Self::reconcile_manifest(payload),
            "exhaustive-completion-report" => Self::completion_report(payload),
            "exhaustive-record-policy" => Self::record_policy(payload),
            _ => None,
        }
    }

    fn request_classify(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let text = obj.get("text")?.as_str()?;
        let lower = PythonText::lowercase(text);
        let normalized = lower
            .split(PythonText::whitespace)
            .filter(|part| !part.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        let is_exhaustive =
            !normalized.is_empty() && EXHAUSTIVE_KEYWORDS.iter().any(|kw| normalized.contains(kw));
        let bootstrap_kind = if !is_exhaustive {
            None
        } else if lower.contains("워크트리") || lower.contains("worktree") {
            Some("worktrees")
        } else if lower.contains("브랜치") || lower.contains("branch") {
            Some("merged_branches")
        } else if ROUTE_TOKENS.iter().any(|tok| lower.contains(tok)) {
            Some("route_pages")
        } else {
            None
        };
        Some(json!({"is_exhaustive": is_exhaustive, "bootstrap_kind": bootstrap_kind}))
    }

    fn reconcile_manifest(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let kind = obj.get("kind")?.as_str()?;
        let raw_entries = obj.get("entries")?.as_array()?;
        if raw_entries.len() > MAX_ENTRIES {
            return None;
        }
        let mut entries = Vec::with_capacity(raw_entries.len());
        let mut known = BTreeSet::new();
        for item in raw_entries {
            let pair = item.as_array().filter(|a| a.len() == 2)?;
            let id = pair[0].as_str()?;
            let status = opt_str(&pair[1])?;
            known.insert(id);
            entries.push((id, status));
        }
        let current_items = match obj.get("current_items")? {
            Value::Null => None,
            Value::Array(items) => {
                if items.len() > MAX_ENTRIES {
                    return None;
                }
                Some(
                    items
                        .iter()
                        .map(Value::as_str)
                        .collect::<Option<Vec<_>>>()?,
                )
            }
            _ => return None,
        };
        let new_candidates: Vec<&str> = match &current_items {
            Some(items) => items
                .iter()
                .copied()
                .filter(|id| !known.contains(id))
                .collect(),
            None => Vec::new(),
        };
        let current_set: Option<BTreeSet<&str>> = current_items
            .as_ref()
            .map(|items| items.iter().copied().collect());
        let removal_kind = matches!(kind, "worktrees" | "merged_branches");
        let (mut verified_done, mut preserved, mut blocked, mut unexamined) = (0usize, 0, 0, 0);
        let (mut unexamined_ids, mut blocked_ids) = (Vec::new(), Vec::new());
        for (item_id, status_opt) in &entries {
            let mut status = status_opt.unwrap_or("unexamined");
            if status == "verified_done"
                && removal_kind
                && current_set
                    .as_ref()
                    .is_some_and(|set| set.contains(*item_id))
            {
                status = "unexamined";
            }
            match status {
                "verified_done" => verified_done += 1,
                "preserved" => preserved += 1,
                "blocked" => {
                    blocked += 1;
                    blocked_ids.push(*item_id);
                }
                _ => {
                    unexamined += 1;
                    unexamined_ids.push(*item_id);
                }
            }
        }
        let total = entries.len();
        let summary_line = format!(
            "열거 {total} / 완료 {verified_done} / 보존 {preserved} / 차단 {blocked} / 미조사 {unexamined}"
        );
        Some(json!({
            "total": total,
            "verified_done": verified_done,
            "preserved": preserved,
            "blocked": blocked,
            "unexamined": unexamined,
            "new_candidates": new_candidates,
            "unexamined_ids": unexamined_ids,
            "blocked_ids": blocked_ids,
            "summary_line": summary_line,
        }))
    }

    fn completion_report(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "failures" if obj.len() == 7 => {
                let unexamined = obj.get("unexamined")?.as_u64()?;
                let blocked = obj.get("blocked")?.as_u64()?;
                let summary_line = obj.get("summary_line")?.as_str()?;
                let unexamined_ids = str_list(obj.get("unexamined_ids")?)?;
                let blocked_ids = str_list(obj.get("blocked_ids")?)?;
                let command = obj.get("command")?.as_str()?;
                let mut failures = Vec::new();
                if unexamined > 0 {
                    let sample = sample_four(&unexamined_ids);
                    failures.push(format!(
                        "exhaustive manifest has {unexamined} unexamined item(s) ({summary_line}); continue the next batch now: {sample}; record each result with {command}"
                    ));
                }
                if blocked > 0 {
                    let sample = sample_four(&blocked_ids);
                    failures.push(format!(
                        "exhaustive manifest has {blocked} blocked item(s) ({summary_line}); report partial progress with per-item blockers: {sample}; change a resolved item with {command}"
                    ));
                }
                Some(json!({"failures": failures}))
            }
            "stop_note" if obj.len() == 4 => {
                let actionable = obj.get("has_actionable_remaining")?.as_bool()?;
                let summary_line = obj.get("summary_line")?.as_str()?;
                let batch = str_list(obj.get("batch")?)?;
                let note = (actionable && !batch.is_empty()).then(|| {
                    format!(
                        "Exhaustive manifest remaining ({summary_line}). Continue the next batch now (do not stop early): {}",
                        batch.join(", ")
                    )
                });
                Some(json!({"note": note}))
            }
            _ => None,
        }
    }

    fn record_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_cli" if obj.len() == 3 => {
                let has_items = obj.get("has_items")?.as_bool()?;
                let status = opt_str(obj.get("status")?)?;
                let missing = has_items && !status.is_some_and(|s| !s.is_empty());
                let error = missing.then_some("--item needs --status");
                Some(json!({"valid": !missing, "error": error}))
            }
            "validate_transition" if obj.len() == 4 => {
                let status = obj.get("status")?.as_str()?;
                let reason = obj.get("reason")?.as_str()?;
                let item_exists = obj.get("item_exists")?.as_bool()?;
                let trimmed = reason.trim_matches(PythonText::whitespace);
                if !matches!(
                    status,
                    "unexamined" | "verified_done" | "preserved" | "blocked"
                ) {
                    return transition_err("value", format!("invalid manifest status: {status}"));
                }
                if matches!(status, "preserved" | "blocked") && trimmed.is_empty() {
                    return transition_err(
                        "value",
                        format!("status '{status}' requires a non-empty reason"),
                    );
                }
                if !item_exists {
                    return transition_err("key", "unknown manifest item");
                }
                Some(
                    json!({"valid": true, "error_kind": null, "error": null, "trimmed_reason": trimmed}),
                )
            }
            "plan_and_count" if obj.len() == 5 => {
                let explicit_items = str_list(obj.get("explicit_items")?)?;
                let remaining = opt_str(obj.get("remaining")?)?;
                let status = opt_str(obj.get("status")?)?;
                let unexamined = str_list(obj.get("unexamined")?)?;
                let explicit_set: BTreeSet<&str> = explicit_items.iter().copied().collect();
                let mut updates: Vec<Value> = Vec::new();
                for item in explicit_items {
                    updates.push(json!([item, status]));
                }
                if let Some(rem) = remaining.filter(|s| !s.is_empty()) {
                    for item in unexamined {
                        if !explicit_set.contains(item) {
                            updates.push(json!([item, rem]));
                        }
                    }
                }
                if updates.is_empty() {
                    return Some(json!({
                        "valid": false,
                        "error": "name items with --item, or pass --remaining",
                        "updates": [],
                    }));
                }
                Some(json!({"valid": true, "error": null, "updates": updates}))
            }
            "count_statuses" if obj.len() == 2 => {
                let raw = obj.get("statuses")?.as_array()?;
                if raw.len() > MAX_ENTRIES {
                    return None;
                }
                let mut counts: Map<String, Value> = Map::new();
                for item in raw {
                    let state = opt_str(item)?.unwrap_or("unexamined");
                    let next = counts.get(state).and_then(Value::as_u64).unwrap_or(0) + 1;
                    counts.insert(state.to_owned(), json!(next));
                }
                Some(json!({"counts": counts}))
            }
            _ => None,
        }
    }
}

fn sample_four(ids: &[&str]) -> String {
    ids.iter().take(4).copied().collect::<Vec<_>>().join(", ")
}

fn transition_err(kind: &str, message: impl Into<String>) -> Option<Value> {
    Some(
        json!({"valid": false, "error_kind": kind, "error": message.into(), "trimmed_reason": null}),
    )
}

fn str_list(value: &Value) -> Option<Vec<&str>> {
    value
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text.as_str())),
        _ => None,
    }
}

#[cfg(test)]
#[path = "exhaustive_record_policy_tests.rs"]
mod tests;
