//! owner: HQ status and inbox reads; allowed imports: bounded file reader, Python text, JSON, std;
//! forbidden imports: state writes, process control, network and authorization policy;
//! callers/tests: completion probe and agent_sub_run; verification: HQ CLI fixtures.
use crate::{
    python_input_file::{FileRead, PythonInputFile},
    python_text::PythonText,
};
use serde_json::{json, Map, Value};
use std::{fs, io::ErrorKind, path::Path};

const MAX_BYTES: u64 = 256 * 1024;
const MAX_CHAIN: usize = 20;

// Outer None declines the operation. Inner None means Python sees no record.
fn record(path: &Path) -> Option<Option<Map<String, Value>>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && meta.len() <= MAX_BYTES => {}
        Ok(meta) if meta.is_symlink() || meta.is_dir() || meta.len() > MAX_BYTES => {
            return Some(None)
        }
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(None),
        _ => return None,
    }
    let FileRead::Bytes(bytes) = PythonInputFile::read(path.as_os_str(), MAX_BYTES, false)? else {
        return None;
    };
    match serde_json::from_slice::<Value>(&bytes).ok()? {
        Value::Object(fields) if fields.values().all(lossless) => Some(Some(fields)),
        Value::Object(_) => None,
        _ => Some(None),
    }
}

fn lossless(value: &Value) -> bool {
    match value {
        // Large Python integers can decode as floats in serde_json.
        Value::Number(number) => !number.is_f64(),
        Value::Array(items) => items.iter().all(lossless),
        Value::Object(fields) => fields.values().all(lossless),
        _ => true,
    }
}

fn id(text: &str) -> Option<&str> {
    let text = text.trim_matches(PythonText::whitespace);
    let initial = |byte: u8| byte.is_ascii_alphanumeric() || byte == b'_';
    let mut bytes = text.bytes();
    (text.len() <= 128
        && initial(bytes.next()?)
        && bytes.all(|byte| initial(byte) || b".:-".contains(&byte)))
    .then_some(text)
}

fn field_id(value: Option<&Value>) -> Option<Option<&str>> {
    match value {
        None | Some(Value::Null | Value::Bool(false)) => Some(None),
        Some(Value::String(text)) => Some(id(text)),
        _ => None,
    }
}

fn fields(record: &Map<String, Value>, keys: &[&str]) -> Map<String, Value> {
    keys.iter()
        .map(|&key| {
            (
                key.to_owned(),
                record.get(key).cloned().unwrap_or(Value::Null),
            )
        })
        .collect()
}

fn run_status(hq: &Path, first: &str) -> Option<Value> {
    id(first)?;
    let mut chain = vec![first.to_owned()];
    loop {
        let path = hq.join("runs").join(chain.last()?).join("status.json");
        let status = match record(&path)? {
            Some(status) => status,
            None if chain.len() > 1 => Map::new(),
            None => return None,
        };
        if let Some(next) = field_id(status.get("continuedBy"))?.filter(|next| {
            chain.len() < MAX_CHAIN && !chain.iter().any(|seen| seen.as_str() == *next)
        }) {
            chain.push(next.to_owned());
            continue;
        }
        let mut output = fields(
            &status,
            &[
                "runId",
                "runtime",
                "state",
                "lastStep",
                "summary",
                "sessionId",
                "origin",
                "parentSessionId",
                "permissionBypass",
            ],
        );
        if chain.len() > 1 {
            output.insert("firstRunId".into(), json!(first));
        }
        if status.get("state").and_then(Value::as_str) == Some("permission_needed") {
            output.insert(
                "waitingFor".into(),
                json!("the CEO's answer in the CEO Room; the run goes on by itself once answered"),
            );
        }
        return Some(Value::Object(output));
    }
}

fn status(hq: &Path, kind: &str, key: &str) -> Option<Value> {
    if kind == "run" {
        return run_status(hq, key);
    }
    if kind != "request" {
        return None;
    }
    id(key)?;
    let folder = hq.join("sub-requests");
    if let Some(done) =
        record(&folder.join(format!("{key}.processed.json")))?.filter(|item| !item.is_empty())
    {
        return run_status(hq, done.get("runId")?.as_str()?);
    }
    if let Some(failed) =
        record(&folder.join(format!("{key}.failed.json")))?.filter(|item| !item.is_empty())
    {
        let error = match failed.get("error") {
            None | Some(Value::Null | Value::Bool(false)) => "",
            Some(Value::String(text)) => text,
            _ => return None,
        };
        return Some(json!({"reqId": key, "state": "refused",
            "error": error.chars().take(300).collect::<String>()}));
    }
    Some(json!({"reqId": key, "state": "pending"}))
}

fn inbox(hq: &Path, session: Option<&str>) -> Option<Value> {
    let folder = hq.join("lead-inbox");
    match fs::symlink_metadata(&folder) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => return Some(json!([])),
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(json!([])),
        Err(_) => return None,
    }
    let mut names = Vec::new();
    for entry in fs::read_dir(&folder).ok()? {
        let name = entry.ok()?.file_name();
        let name = name.to_str()?;
        if name.ends_with(".json") && !name.ends_with(".done.json") {
            names.push(name.to_owned());
        }
    }
    names.sort_unstable();
    let mut items = Vec::new();
    for name in names {
        let stem = name.strip_suffix(".json")?;
        if folder.join(format!("{stem}.done.json")).try_exists().ok()? {
            continue;
        }
        let Some(item) = record(&folder.join(&name))? else {
            continue;
        };
        if field_id(item.get("id"))? != Some(stem) {
            continue;
        }
        if let Some(session) = session {
            let assignment = record(&folder.join(format!(".{stem}.hq.json")))?;
            let assigned = field_id(assignment.as_ref().and_then(|meta| meta.get("sessionId")))?;
            if assigned.is_some_and(|assigned| assigned != session) {
                continue;
            }
        }
        items.push(fields(&item, &["id", "title", "request", "createdAt"]));
    }
    Some(json!(items))
}

pub(super) fn read(operation: &str, payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    if !project.is_absolute() || !project.is_dir() {
        return None;
    }
    let hq = project.join(".moru/hq");
    let value = match operation {
        "hq-sub-run-status" => status(
            &hq,
            payload.get("kind")?.as_str()?,
            payload.get("key")?.as_str()?,
        )?,
        "hq-sub-run-inbox" => inbox(&hq, payload.get("session").and_then(Value::as_str))?,
        _ => return None,
    };
    Some(json!({"value": value}))
}
