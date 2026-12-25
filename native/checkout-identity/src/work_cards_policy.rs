//! owner: work-card input validation, schema-version guard, stale-card liveness policy, reference-context rendering, and CLI list/close outcome assembly.
//! allowed imports: serde_json and crate::python_text::PythonText.
//! forbidden imports: filesystem, SQLite, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_work_cards, work_cards_policy_tests, and test_agent_work_cards_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const MAX_SUMMARY_CHARS: usize = 200;
const MAX_LIVENESS_CHECKS: usize = 20;
const CONTEXT_HEADER: &str = "Open work cards in this repository (reference only; close finished ones with `work-cards close <work id>`):";
const MISSING_ACTIVE_ERROR: &str =
    "work cards: no active card with that work id in this repository";

pub(super) struct WorkCardsPolicy;

impl WorkCardsPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "work-cards-validate-inputs" => Self::validate_inputs(payload),
            "work-cards-stale-state" => Self::stale_state(payload),
            "work-cards-context-lines" => Self::context_lines(payload),
            "work-cards-cli-close" => Self::cli_close(payload),
            _ => None,
        }
    }

    fn validate_inputs(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "open" if obj.len() == 4 => {
                let work_id = obj.get("work_id")?.as_str()?;
                let run_id = obj.get("run_id")?.as_str()?;
                let summary_raw = obj.get("summary")?.as_str()?;
                if !run_id.is_empty() && !is_work_id(run_id) {
                    return Some(json!({"valid": false, "error": "invalid work id"}));
                }
                if !is_work_id(work_id) {
                    return Some(json!({"valid": false, "error": "invalid work id"}));
                }
                let collapsed: String = summary_raw
                    .split(PythonText::whitespace)
                    .filter(|part| !part.is_empty())
                    .collect::<Vec<_>>()
                    .join(" ");
                if collapsed.is_empty() || !collapsed.chars().all(PythonText::printable) {
                    return Some(json!({
                        "valid": false,
                        "error": "card summary must be one printable line",
                    }));
                }
                let summary: String = collapsed.chars().take(MAX_SUMMARY_CHARS).collect();
                let effective_run_id = if run_id.is_empty() { work_id } else { run_id };
                Some(json!({
                    "valid": true,
                    "work_id": work_id,
                    "run_id": effective_run_id,
                    "summary": summary,
                }))
            }
            "settle" if obj.len() == 3 => {
                let work_id = obj.get("work_id")?.as_str()?;
                let state = obj.get("state")?.as_str()?;
                if !matches!(state, "done" | "cancelled") {
                    return Some(json!({
                        "valid": false,
                        "error": "cards settle only to ('done', 'cancelled')",
                    }));
                }
                if !is_work_id(work_id) {
                    return Some(json!({"valid": false, "error": "invalid work id"}));
                }
                Some(json!({"valid": true, "work_id": work_id, "state": state}))
            }
            "schema_version" if obj.len() == 2 => {
                let version = obj.get("version")?.as_i64()?;
                if matches!(version, 0..=3) {
                    Some(json!({"valid": true, "version": version}))
                } else {
                    Some(json!({
                        "valid": false,
                        "error": format!("unsupported work-card schema version {version}"),
                    }))
                }
            }
            _ => None,
        }
    }

    fn stale_state(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        let project_exists = obj.get("project_exists")?.as_bool()?;
        let registry_state = obj.get("registry_state")?.as_str()?;
        let settled = if !project_exists || registry_state.is_empty() {
            "cancelled"
        } else if registry_state == "completed" {
            "done"
        } else if registry_state == "cancelled" {
            "cancelled"
        } else {
            ""
        };
        Some(json!({
            "settled_state": settled,
            "is_stale": !settled.is_empty(),
        }))
    }

    fn context_lines(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let live = obj.get("live")?.as_array()?;
        let unchecked = obj.get("unchecked")?.as_u64()?;
        let max_items = usize::try_from(obj.get("max_items")?.as_u64()?).ok()?;
        if live.len() > MAX_LIVENESS_CHECKS {
            return None;
        }
        if live.is_empty() && unchecked == 0 {
            return Some(json!({"lines": [], "hidden": 0}));
        }
        let mut lines = Vec::with_capacity(max_items.min(live.len()) + 2);
        lines.push(CONTEXT_HEADER.to_owned());
        let mut shown = 0usize;
        for row in live.iter().take(max_items) {
            let item = row.as_object().filter(|o| o.len() == 4)?;
            let work_id = item.get("work_id")?.as_str()?;
            let command = item.get("command")?.as_str()?;
            let updated_at: String = item.get("updated_at")?.as_str()?.chars().take(10).collect();
            let summary = item.get("summary")?.as_str()?;
            lines.push(format!("- {work_id} [{command}, {updated_at}] {summary}"));
            shown += 1;
        }
        let hidden = ((live.len() - shown) as u64).checked_add(unchecked)?;
        if hidden > 0 {
            lines.push(format!("- {hidden} more: `work-cards list`"));
        }
        Some(json!({"lines": lines, "hidden": hidden}))
    }

    fn cli_close(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("command")?.as_str()? {
            "list" if obj.len() == 2 => {
                let include_settled = obj.get("include_settled")?.as_bool()?;
                Some(json!({
                    "valid": true,
                    "mutating": false,
                    "include_settled": include_settled,
                }))
            }
            "close" if obj.len() == 4 => {
                let work_id = obj.get("work_id")?.as_str()?;
                let state = obj.get("state")?.as_str()?;
                let changed_val = obj.get("changed")?;
                let changed = if changed_val.is_null() {
                    None
                } else {
                    Some(changed_val.as_bool()?)
                };
                if !matches!(state, "done" | "cancelled") {
                    return Some(json!({
                        "valid": false,
                        "error": "cards settle only to ('done', 'cancelled')",
                    }));
                }
                if !is_work_id(work_id) {
                    return Some(json!({"valid": false, "error": "invalid work id"}));
                }
                match changed {
                    Some(true) => Some(json!({
                        "valid": true,
                        "found": true,
                        "output": {"work_id": work_id, "state": state},
                    })),
                    Some(false) => Some(json!({
                        "valid": true,
                        "found": false,
                        "error": MISSING_ACTIVE_ERROR,
                    })),
                    None => Some(json!({"valid": true, "found": Value::Null})),
                }
            }
            _ => None,
        }
    }
}

fn is_work_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

#[cfg(test)]
#[path = "work_cards_policy_tests.rs"]
mod tests;
