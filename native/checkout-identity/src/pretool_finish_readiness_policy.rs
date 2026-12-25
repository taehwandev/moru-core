//! owner: Claude/shared PreToolUse finish-readiness argv parsing and gate-ledger admission evaluation.
//! allowed imports: serde_json and std::collections::HashSet.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, claude_pretool_finish_readiness, and PreToolUse parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

const MAX_LIST: usize = 256;
const RETROSPECTIVE_GATE: &str = "retrospective check";

pub(super) struct PretoolFinishReadinessPolicy;

impl PretoolFinishReadinessPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "pretool-finish-readiness-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "parse_finish_argv" if obj.len() == 2 => Self::parse_finish_argv(obj),
            "evaluate_readiness" if obj.len() == 8 => Self::evaluate_readiness(obj),
            _ => None,
        }
    }

    fn parse_finish_argv(obj: &Map<String, Value>) -> Option<Value> {
        let command = Self::str_vec(obj.get("command")?)?;
        let mut slice: &[String] = &command;
        if slice.len() > 2 && Self::posix_basename(&slice[1]) == "agent-hook.py" {
            slice = &slice[1..];
        }
        let skip = Some(json!({
            "check": false,
            "project_arg": Value::Null,
            "evidence_arg": Value::Null,
            "has_retrospective_record": false,
        }));
        if slice.len() < 2
            || slice[1] != "finish"
            || slice
                .iter()
                .any(|t| t.as_str() == "--help" || t.as_str() == "-h")
        {
            return skip;
        }
        let mut project_arg: Option<String> = None;
        let mut evidence_arg: Option<String> = None;
        let mut has_retrospective_record = false;
        for index in 2..slice.len() {
            let token = &slice[index];
            if token == "--" {
                break;
            }
            let (name, has_eq, inline) = match token.split_once('=') {
                Some((n, v)) => (n, true, v),
                None => (token.as_str(), false, ""),
            };
            if !matches!(name, "--project" | "--evidence" | "--retrospective-record") {
                continue;
            }
            let value = if has_eq {
                inline
            } else if index + 1 < slice.len() {
                slice[index + 1].as_str()
            } else {
                ""
            };
            if name == "--retrospective-record" {
                has_retrospective_record =
                    !value.is_empty() && (has_eq || !value.starts_with("--"));
                continue;
            }
            if value.is_empty() || value.starts_with("--") {
                return skip;
            }
            if name == "--project" {
                project_arg = Some(value.to_owned());
            } else {
                evidence_arg = Some(value.to_owned());
            }
        }
        Some(json!({
            "check": true,
            "project_arg": project_arg,
            "evidence_arg": evidence_arg,
            "has_retrospective_record": has_retrospective_record,
        }))
    }

    fn evaluate_readiness(obj: &Map<String, Value>) -> Option<Value> {
        let gates = Self::str_vec(obj.get("gates")?)?;
        let satisfied_vec = Self::str_vec(obj.get("satisfied_gates")?)?;
        let has_retro_record = obj.get("has_retrospective_record")?.as_bool()?;
        let has_retro_contract = obj.get("has_retrospective_contract")?.as_bool()?;
        let retro_left_to_finish = obj.get("retrospective_left_to_finish")?.as_bool()?;
        let has_warnings = obj.get("has_warnings")?.as_bool()?;
        let cancelled_or_superseded = obj.get("cancelled_or_superseded")?.as_bool()?;
        if cancelled_or_superseded {
            return Some(json!({"denied": false, "remaining": [], "reason": ""}));
        }
        let satisfied: HashSet<&str> = satisfied_vec.iter().map(String::as_str).collect();
        let mut remaining: Vec<String> = gates
            .into_iter()
            .filter(|g| {
                !matches!(g.as_str(), "finish" | "commit readiness" | "request intake")
                    && !satisfied.contains(g.as_str())
            })
            .collect();
        if has_retro_record || (!has_retro_contract && retro_left_to_finish) {
            if let Some(pos) = remaining
                .iter()
                .position(|g| g.as_str() == RETROSPECTIVE_GATE)
            {
                remaining.remove(pos);
            }
        }
        if has_warnings {
            return Some(json!({
                "denied": true,
                "remaining": remaining,
                "reason": "Moru lifecycle: finish prerequisites cannot be read. Inspect the bound run with gate-batch --template and correct its evidence before finish.",
            }));
        }
        if remaining.is_empty() {
            return Some(json!({"denied": false, "remaining": [], "reason": ""}));
        }
        let formatted = Self::py_list_repr(&remaining)?;
        let record_hint = if remaining.len() == 1 && remaining[0] == RETROSPECTIVE_GATE {
            " Submit its fields with finish --retrospective-record or record the gate first."
        } else {
            ""
        };
        let reason = format!(
            "Moru lifecycle: finish must wait for successful gate evidence: {formatted}. \
             Check the Remaining route gates result and record the missing evidence before finish.{record_hint}"
        );
        Some(json!({"denied": true, "remaining": remaining, "reason": reason}))
    }

    fn py_list_repr(items: &[String]) -> Option<String> {
        let mut out = String::from("[");
        for (i, item) in items.iter().enumerate() {
            if item
                .chars()
                .any(|c| c == '\'' || c == '\\' || c.is_control())
            {
                return None;
            }
            if i > 0 {
                out.push_str(", ");
            }
            out.push('\'');
            out.push_str(item);
            out.push('\'');
        }
        out.push(']');
        Some(out)
    }

    fn posix_basename(path: &str) -> &str {
        let trimmed = path.trim_end_matches('/');
        if trimmed.is_empty() {
            ""
        } else {
            trimmed.rsplit('/').next().unwrap_or("")
        }
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_LIST {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "pretool_finish_readiness_policy_tests.rs"]
mod tests;
