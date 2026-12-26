//! owner: Pure work-card lifecycle evidence extraction, registry-runs parsing, schema migration planning, row normalization, and CLI argument validation for Unit #17.
//! allowed imports: crate::python_text::PythonText, serde_json, std::collections::HashSet.
//! forbidden imports: filesystem, SQLite, process execution, environment reads, credentials, locks, and writes.
//! callers/tests: completion_process, agent_work_cards, work_cards_lifecycle_policy_tests, and test_agent_work_cards_phase2_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const SCHEMA_VERSION: i64 = 3;
const MIGRATION_COLUMNS: [&str; 3] = ["run_id", "runtime", "session_id"];
const MAX_ROWS: usize = 256;
const MAX_REGISTRY_RUNS: usize = 2048;
const MAX_ARGV: usize = 64;
const MAX_COLUMNS: usize = 64;

pub(super) struct WorkCardsLifecyclePolicy;

impl WorkCardsLifecyclePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "work-cards-lifecycle-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "extract_work_id" if obj.len() == 2 => Self::extract_work_id(obj.get("payload")?),
            "start_evidence_extract" if obj.len() == 4 => Self::start_evidence_extract(obj),
            "parse_registry_runs" if obj.len() == 2 => {
                Self::parse_registry_runs(obj.get("payload")?)
            }
            "plan_schema_migration" if obj.len() == 3 => Self::plan_schema_migration(obj),
            "normalize_list_rows" if obj.len() == 2 => Self::normalize_list_rows(obj),
            "cli_parse" if obj.len() == 2 => Self::cli_parse(obj),
            _ => None,
        }
    }

    fn extract_work_id(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let work_id = Self::read_work_id(obj)?;
        if is_work_id(&work_id) {
            Some(json!({"valid": true, "work_id": work_id}))
        } else {
            Some(json!({"valid": false, "error": "invalid work id"}))
        }
    }

    fn start_evidence_extract(obj: &Map<String, Value>) -> Option<Value> {
        let payload = obj.get("payload")?.as_object()?;
        let parent_name = obj.get("evidence_parent_name")?.as_str()?;
        let summary = obj.get("summary")?.as_str()?;
        let work_id = Self::read_work_id(payload)?;
        if !is_work_id(&work_id) {
            return Some(json!({"valid": false, "error": "invalid work id"}));
        }
        let run_id = if is_work_id(parent_name) {
            parent_name
        } else {
            ""
        };
        let should_open = !summary.trim_matches(PythonText::whitespace).is_empty();
        let (runtime, session_id) = match payload.get("runtime_session") {
            Some(Value::Object(sess)) => (
                Self::str_or_empty(sess.get("runtime"))?,
                Self::str_or_empty(sess.get("session_id"))?,
            ),
            _ => (String::new(), String::new()),
        };
        Some(json!({
            "valid": true,
            "work_id": work_id,
            "run_id": run_id,
            "should_open": should_open,
            "runtime": runtime,
            "session_id": session_id,
        }))
    }

    fn parse_registry_runs(payload: &Value) -> Option<Value> {
        let Some(obj) = payload.as_object() else {
            return Some(json!({"type_error": false, "runs": {}}));
        };
        match obj.get("runs") {
            None | Some(Value::String(_)) | Some(Value::Object(_)) => {
                Some(json!({"type_error": false, "runs": {}}))
            }
            Some(Value::Null | Value::Bool(_) | Value::Number(_)) => {
                Some(json!({"type_error": true}))
            }
            Some(Value::Array(items)) => {
                if items.len() > MAX_REGISTRY_RUNS {
                    return None;
                }
                let mut runs = Map::new();
                for item in items {
                    let Some(row) = item.as_object() else {
                        continue;
                    };
                    let Some(run_id) = row.get("run_id").and_then(Value::as_str) else {
                        continue;
                    };
                    let state = Self::str_or_empty(row.get("state"))?;
                    runs.insert(run_id.to_owned(), Value::String(state));
                }
                Some(json!({"type_error": false, "runs": Value::Object(runs)}))
            }
        }
    }

    fn plan_schema_migration(obj: &Map<String, Value>) -> Option<Value> {
        let version = strict_i64(obj.get("version")?)?;
        let existing_arr = obj.get("existing_columns")?.as_array()?;
        if existing_arr.len() > MAX_COLUMNS {
            return None;
        }
        if !(0..=SCHEMA_VERSION).contains(&version) {
            return Some(json!({
                "valid": false,
                "error": format!("unsupported work-card schema version {version}"),
            }));
        }
        let mut existing = HashSet::with_capacity(existing_arr.len());
        for col in existing_arr {
            existing.insert(col.as_str()?);
        }
        let mut missing = Vec::new();
        let mut alters = Vec::new();
        for col in MIGRATION_COLUMNS {
            if !existing.contains(col) {
                missing.push(col);
                alters.push(format!(
                    "ALTER TABLE cards ADD COLUMN {col} TEXT NOT NULL DEFAULT ''"
                ));
            }
        }
        Some(json!({
            "valid": true,
            "missing_columns": missing,
            "alter_statements": alters,
            "target_version": SCHEMA_VERSION,
        }))
    }

    fn normalize_list_rows(obj: &Map<String, Value>) -> Option<Value> {
        let rows = obj.get("rows")?.as_array()?;
        if rows.len() > MAX_ROWS {
            return None;
        }
        let mut cards = Vec::with_capacity(rows.len());
        for row in rows {
            let mut card = row.as_object()?.clone();
            card.remove("repo");
            for col in MIGRATION_COLUMNS {
                card.entry(col.to_owned())
                    .or_insert_with(|| Value::String(String::new()));
            }
            cards.push(Value::Object(card));
        }
        Some(json!({"cards": cards}))
    }

    fn cli_parse(obj: &Map<String, Value>) -> Option<Value> {
        let raw_argv = obj.get("argv")?.as_array()?;
        if raw_argv.len() > MAX_ARGV {
            return None;
        }
        let argv: Vec<&str> = raw_argv.iter().map(Value::as_str).collect::<Option<_>>()?;
        if argv.iter().any(|&s| matches!(s, "-h" | "--help")) {
            return None;
        }
        let (mut project, mut i) = (None, 0usize);
        while i < argv.len() {
            if argv[i] == "--project" {
                match argv.get(i + 1).copied() {
                    Some(v) if !v.starts_with('-') => {
                        project = Some(v);
                        i += 2;
                    }
                    _ => return Some(json!({"valid": false, "error": "invalid --project"})),
                }
            } else if let Some(rest) = argv[i].strip_prefix("--project=") {
                project = Some(rest);
                i += 1;
            } else {
                break;
            }
        }
        let Some(&cmd) = argv.get(i) else {
            return Some(json!({"valid": false, "error": "missing command"}));
        };
        let rest = &argv[i + 1..];
        match cmd {
            "list" if rest.iter().all(|&a| a == "--all") => Some(json!({
                "valid": true,
                "command": "list",
                "project": project,
                "include_settled": !rest.is_empty(),
            })),
            "list" => Some(json!({"valid": false, "error": "invalid list arguments"})),
            "resume" if rest.is_empty() => {
                Some(json!({"valid": true, "command": "resume", "project": project}))
            }
            "resume" => Some(json!({"valid": false, "error": "invalid resume arguments"})),
            "close" => Self::parse_close_args(project, rest),
            _ => Some(json!({"valid": false, "error": "unknown command"})),
        }
    }

    fn parse_close_args(project: Option<&str>, rest: &[&str]) -> Option<Value> {
        let (mut work_id, mut state, mut j) = (None, "done", 0usize);
        while j < rest.len() {
            let (val, step) = if rest[j] == "--state" {
                (rest.get(j + 1).copied(), 2)
            } else if let Some(v) = rest[j].strip_prefix("--state=") {
                (Some(v), 1)
            } else if rest[j].starts_with('-') || work_id.is_some() {
                return Some(json!({"valid": false, "error": "invalid close arguments"}));
            } else {
                work_id = Some(rest[j]);
                j += 1;
                continue;
            };
            let Some(v) = val.filter(|&v| matches!(v, "done" | "cancelled")) else {
                return Some(json!({"valid": false, "error": "invalid --state value"}));
            };
            state = v;
            j += step;
        }
        match work_id {
            Some(wid) => Some(json!({
                "valid": true, "command": "close", "project": project, "work_id": wid, "state": state,
            })),
            None => Some(json!({"valid": false, "error": "missing work_id"})),
        }
    }

    fn read_work_id(obj: &Map<String, Value>) -> Option<String> {
        match obj.get("work") {
            None | Some(Value::Null | Value::Bool(false)) => Some(String::new()),
            Some(Value::String(s)) if s.is_empty() => Some(String::new()),
            Some(Value::Array(a)) if a.is_empty() => Some(String::new()),
            Some(Value::Object(work)) => Self::str_or_empty(work.get("id")),
            _ => None,
        }
    }

    fn str_or_empty(val: Option<&Value>) -> Option<String> {
        match val {
            None | Some(Value::Null | Value::Bool(false)) => Some(String::new()),
            Some(Value::String(s)) => Some(s.clone()),
            Some(Value::Number(n)) if n.as_i64() == Some(0) || n.as_f64() == Some(0.0) => {
                Some(String::new())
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

fn strict_i64(value: &Value) -> Option<i64> {
    (!value.is_boolean()).then(|| value.as_i64()).flatten()
}

#[cfg(test)]
#[path = "work_cards_lifecycle_policy_tests.rs"]
mod tests;
