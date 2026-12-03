//! owner: bounded HQ lead wait observations; allowed imports: bounded file reader, Python text, JSON, std;
//! forbidden imports: clocks, polling decisions, state writes and terminal actions;
//! callers/tests: agent_lead_handoff, test_agent_sub_run; verification: wait observation fixtures.
use crate::{
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Map, Value};
use std::{fs, io::ErrorKind, path::Path};

const MAX_PERMISSION_BYTES: u64 = 256 * 1024;
const SUMMARY_CHARS: usize = 400;

fn permission(path: &Path) -> Option<Map<String, Value>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && meta.len() <= MAX_PERMISSION_BYTES => {}
        Ok(meta) if meta.is_symlink() || meta.is_dir() || meta.len() > MAX_PERMISSION_BYTES => {
            return Some(Map::new());
        }
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(Map::new()),
        _ => return None,
    }
    let FileRead::Bytes(bytes) =
        PythonInputFile::read(path.as_os_str(), MAX_PERMISSION_BYTES, false)?
    else {
        return None;
    };
    match serde_json::from_slice::<Value>(&bytes).ok()? {
        Value::Object(fields) if fields.values().all(lossless) => Some(fields),
        Value::Object(_) => None,
        _ => Some(Map::new()),
    }
}

fn lossless(value: &Value) -> bool {
    match value {
        Value::Number(number) => !number.is_f64(),
        Value::Array(items) => items.iter().all(lossless),
        Value::Object(fields) => fields.values().all(lossless),
        _ => true,
    }
}

fn clip(text: &str) -> String {
    let compact = text
        .split(PythonText::whitespace)
        .filter(|word| !word.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    if compact.chars().count() <= SUMMARY_CHARS {
        return compact;
    }
    let mut clipped: String = compact.chars().take(SUMMARY_CHARS - 1).collect();
    clipped.push('…');
    clipped
}

pub(super) fn observe(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    let tail = payload.get("tail")?.as_str()?;
    let mut bytes = tail.bytes();
    let first = bytes.next()?;
    if !project.is_absolute()
        || tail.len() > 128
        || !(first.is_ascii_alphanumeric() || first == b'_')
        || !bytes.all(|byte| byte.is_ascii_alphanumeric() || b"_.:-".contains(&byte))
    {
        return None;
    }
    let path = project
        .join(".moru/hq/runs")
        .join(tail)
        .join("permission.json");
    Some(json!({
        "permission": permission(&path)?,
        "summary": clip(payload.get("summary")?.as_str()?),
    }))
}
