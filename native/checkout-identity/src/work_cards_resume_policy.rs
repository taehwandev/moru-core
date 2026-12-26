//! owner: Pure work-card Codex resume session-binding validation, menu formatting, selection parsing, and launch-argv assembly for Unit #17.
//! allowed imports: crate::python_text::PythonText, serde_json.
//! forbidden imports: filesystem, SQLite, process execution, environment reads, credentials, locks, and writes.
//! callers/tests: completion_process, agent_work_card_resume, work_cards_resume_policy_tests, and test_agent_work_cards_phase2_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const MAX_OPTIONS: usize = 256;
const EMPTY_MENU_ERROR: &str = "no tasks with a recorded Codex session in this repository";
const INVALID_CHOICE_ERROR: &str = "choose a number from the displayed task list";

pub(super) struct WorkCardsResumePolicy;

impl WorkCardsResumePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "work-cards-resume-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "resolve_session_binding" if obj.len() == 8 => Self::resolve_session_binding(obj),
            "format_menu" if obj.len() == 2 => Self::format_menu(obj),
            "parse_selection" if obj.len() == 4 => Self::parse_selection(obj),
            "build_launch_command" if obj.len() == 3 => Self::build_launch_command(obj),
            _ => None,
        }
    }

    fn resolve_session_binding(obj: &Map<String, Value>) -> Option<Value> {
        let card_runtime = obj.get("card_runtime")?.as_str()?;
        let card_session = obj.get("card_session_id")?.as_str()?;
        let card_work_id = obj.get("card_work_id")?.as_str()?;
        let card_run_id = obj.get("card_run_id")?.as_str()?;
        let has_evidence = obj.get("has_evidence")?.as_bool()?;
        let ev_work_id = opt_str(obj.get("evidence_work_id")?)?;
        let ev_runtime = opt_str(obj.get("evidence_runtime")?)?;
        let ev_session = opt_str(obj.get("evidence_session_id")?)?;

        if !card_runtime.is_empty() || !card_session.is_empty() {
            if card_runtime == "codex" && is_canonical_uuid(card_session) {
                return Some(json!({"session_id": card_session, "source": "direct"}));
            }
            return Some(json!({"session_id": "", "source": "rejected"}));
        }
        let effective_run = if !card_run_id.is_empty() {
            card_run_id
        } else {
            card_work_id
        };
        if !is_work_id(effective_run) {
            return Some(json!({"session_id": "", "source": "invalid_run_id"}));
        }
        if !has_evidence {
            return Some(json!({"session_id": "", "source": "missing_evidence"}));
        }
        if ev_work_id != Some(card_work_id) {
            return Some(json!({"session_id": "", "source": "work_id_mismatch"}));
        }
        match (ev_runtime, ev_session) {
            (Some("codex"), Some(sid)) if is_canonical_uuid(sid) => {
                Some(json!({"session_id": sid, "source": "legacy"}))
            }
            _ => Some(json!({"session_id": "", "source": "rejected"})),
        }
    }

    fn format_menu(obj: &Map<String, Value>) -> Option<Value> {
        let entries = obj.get("entries")?.as_array()?;
        if entries.len() > MAX_OPTIONS {
            return None;
        }
        let mut menu = Vec::new();
        for item in entries {
            let row = item.as_object()?;
            if row.len() != 4 {
                return None;
            }
            let summary = row.get("summary")?.as_str()?;
            let state = row.get("state")?.as_str()?;
            let updated_at = row.get("updated_at")?.as_str()?;
            let session_id = row.get("session_id")?.as_str()?;
            if !is_canonical_uuid(session_id) {
                continue;
            }
            let date: String = updated_at.chars().take(10).collect();
            let line = format!("{}. {summary} [{state}, {date}]", menu.len() + 1);
            menu.push(json!([line, session_id]));
        }
        if menu.is_empty() {
            return Some(json!({"valid": false, "error": EMPTY_MENU_ERROR, "menu": []}));
        }
        Some(json!({"valid": true, "error": "", "menu": menu}))
    }

    fn parse_selection(obj: &Map<String, Value>) -> Option<Value> {
        let raw = obj.get("raw_selection")?.as_str()?;
        let count_i64 = strict_i64(obj.get("option_count")?)?;
        let sessions_arr = obj.get("sessions")?.as_array()?;
        if count_i64 < 0
            || sessions_arr.len() > MAX_OPTIONS
            || sessions_arr.len() != count_i64 as usize
        {
            return None;
        }
        let mut sessions = Vec::with_capacity(sessions_arr.len());
        for s in sessions_arr {
            sessions.push(s.as_str()?);
        }
        let cleaned = raw.trim_matches(PythonText::whitespace);
        if cleaned.is_empty() {
            return Some(json!({
                "action": "cancel",
                "index": Value::Null,
                "session_id": "",
                "error": "",
            }));
        }
        if !cleaned.bytes().all(|b| b.is_ascii_digit()) {
            return Some(json!({
                "action": "error",
                "index": Value::Null,
                "session_id": "",
                "error": INVALID_CHOICE_ERROR,
            }));
        }
        let Ok(number) = cleaned.parse::<usize>() else {
            return Some(json!({
                "action": "error",
                "index": Value::Null,
                "session_id": "",
                "error": INVALID_CHOICE_ERROR,
            }));
        };
        if number < 1 || number > sessions.len() {
            return Some(json!({
                "action": "error",
                "index": Value::Null,
                "session_id": "",
                "error": INVALID_CHOICE_ERROR,
            }));
        }
        let sid = sessions[number - 1];
        if !is_canonical_uuid(sid) {
            return Some(json!({
                "action": "error",
                "index": Value::Null,
                "session_id": "",
                "error": "invalid recorded session id",
            }));
        }
        Some(json!({
            "action": "select",
            "index": number - 1,
            "session_id": sid,
            "error": "",
        }))
    }

    fn build_launch_command(obj: &Map<String, Value>) -> Option<Value> {
        let launcher = obj.get("launcher")?.as_str()?;
        let session_id = obj.get("session_id")?.as_str()?;
        if launcher.is_empty() || launcher.contains('\0') || !is_canonical_uuid(session_id) {
            return Some(json!({
                "valid": false,
                "argv": [],
                "error": "invalid resume launch arguments",
            }));
        }
        Some(json!({
            "valid": true,
            "argv": [launcher, "codex", "--harness", "--", "resume", session_id],
            "error": "",
        }))
    }
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    if value.is_null() {
        Some(None)
    } else {
        Some(Some(value.as_str()?))
    }
}

fn is_work_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn is_canonical_uuid(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(idx, byte)| {
            if matches!(idx, 8 | 13 | 18 | 23) {
                byte == b'-'
            } else {
                matches!(byte, b'0'..=b'9' | b'a'..=b'f')
            }
        })
}

fn strict_i64(value: &Value) -> Option<i64> {
    if value.is_boolean() {
        return None;
    }
    value.as_i64()
}

#[cfg(test)]
#[path = "work_cards_resume_policy_tests.rs"]
mod tests;
