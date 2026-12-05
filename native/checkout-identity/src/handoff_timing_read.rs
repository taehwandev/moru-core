//! owner: advisory handoff timing count; allowed imports: bounded file, JSON and text helpers;
//! forbidden imports: timing writes, capsule mutations, providers, authorization;
//! callers/tests: agent_handoff_hook and timing-count fallback fixtures;
//! verification: recovered rows, malformed input, and declined probe paths.
use crate::{
    memory_json::MemoryJson,
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

pub(super) fn count(payload: &Value) -> Option<Value> {
    let path = Path::new(payload.get("path")?.as_str()?);
    if !path.is_absolute() || path.file_name()? != OsStr::new("timings.jsonl") {
        return None;
    }
    let bytes = match PythonInputFile::read(path.as_os_str(), 1024 * 1024, false)? {
        FileRead::Bytes(bytes) => bytes,
        FileRead::Error(_) => return Some(json!({"prior": 0})),
        FileRead::TooLarge => return None,
    };
    let text = std::str::from_utf8(&bytes).ok()?;
    let mut prior = 0;
    for line in PythonText::splitlines(text) {
        if let Some(record) = MemoryJson::decode(line.as_bytes())? {
            if record.get("hook").and_then(Value::as_str) == Some("handoff") {
                prior += 1;
            }
        }
    }
    Some(json!({"prior": prior}))
}
