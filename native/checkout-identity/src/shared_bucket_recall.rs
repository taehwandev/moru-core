//! owner: shared memory recall; allowed imports: JSON, bounded input and Python-compatible text;
//! forbidden imports: bucket resolution, memory writes, network and lifecycle authority;
//! callers/tests: agent_shared_memory_bridge and mailbox memory fixtures;
//! verification: compact ordering, Unicode truncation, and Python fallback.
use crate::{
    memory_json::MemoryJson,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let path = Path::new(payload.get("path")?.as_str()?);
    let bucket = payload.get("bucket")?.as_str()?;
    let limit = bounded(payload, "limit", 1, 40)?;
    let max_chars = bounded(payload, "max_line_chars", 2, 256)?;
    if !path.is_absolute() {
        return None;
    }
    let document = match PythonInputFile::read(path.as_os_str(), 256 * 1024, false)? {
        FileRead::Bytes(bytes) => MemoryJson::decode(&bytes)?.unwrap_or(Value::Null),
        FileRead::Error(_) => Value::Null,
        FileRead::TooLarge => return None,
    };
    let entries = document.get("entries").and_then(Value::as_array);
    let mut lines = Vec::new();
    for row in entries.into_iter().flatten().filter_map(Value::as_object) {
        if row.get("status").is_some_and(|value| value != "active") {
            continue;
        }
        let text = optional_text(row.get("text"))?
            .split(PythonText::whitespace)
            .filter(|word| !word.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        if text.is_empty() {
            continue;
        }
        let text = if text.chars().count() > max_chars {
            let shortened: String = text.chars().take(max_chars - 1).collect();
            format!("{}…", shortened.trim_end_matches(PythonText::whitespace))
        } else {
            text
        };
        let repo = optional_text(row.get("repo"))?;
        lines.push(format!(
            "[{}] {text}",
            if repo.is_empty() { bucket } else { repo }
        ));
        if lines.len() == limit {
            break;
        }
    }
    Some(json!({"lines": lines}))
}

fn optional_text(value: Option<&Value>) -> Option<&str> {
    match value {
        None | Some(Value::Null) => Some(""),
        Some(value) => value.as_str(),
    }
}

fn bounded(payload: &Value, field: &str, min: u64, max: u64) -> Option<usize> {
    let value = payload.get(field)?.as_u64()?;
    (min..=max).contains(&value).then_some(value as usize)
}
