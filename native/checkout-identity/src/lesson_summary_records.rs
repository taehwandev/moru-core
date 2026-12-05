//! owner: read-only accepted and promoted lesson summary records;
//! allowed imports: local state read guards, filesystem metadata and JSON;
//! forbidden imports: lesson promotion, mutation and authority policy;
//! callers/tests: registry read probe, global lesson summary and recurrence fixtures;
//! verification: newest-filename limit and stable projection of display fields.

use crate::callback_state::LocalState;
use serde_json::{json, Map, Value};
use std::{fs, path::Path};

const FIELDS: [&str; 5] = [
    "lesson_id",
    "failure_type",
    "root_cause",
    "next_action",
    "promotion_status",
];
const MAX_ENTRIES: usize = 4096;
const MAX_RECORD_BYTES: u64 = 16 * 1024;

pub(super) fn snapshot(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let limit = usize::try_from(payload.get("limit")?.as_u64()?).ok()?;
    if !root.is_absolute() || limit > 256 || payload.as_object()?.len() != 2 {
        return None;
    }
    LocalState::safe_path(Path::new("/"), root)?;
    let lessons = root.join("lessons");
    LocalState::safe_path(root, &lessons)?;
    Some(json!({
        "accepted": records(&lessons.join("accepted"), limit)?,
        "promoted": records(&lessons.join("promoted"), limit)?,
    }))
}

fn records(directory: &Path, limit: usize) -> Option<Vec<Value>> {
    if LocalState::absent_dir(directory)? || limit == 0 {
        return Some(Vec::new());
    }
    let mut names = Vec::new();
    for (index, entry) in fs::read_dir(directory).ok()?.enumerate() {
        if index == MAX_ENTRIES {
            return None;
        }
        let name = entry.ok()?.file_name().into_string().ok()?;
        if name.ends_with(".json") {
            names.push(name);
        }
    }
    names.sort_unstable_by(|a, b| b.cmp(a));
    names
        .into_iter()
        .take(limit)
        .map(|name| project(&directory.join(name)))
        .collect()
}

fn project(path: &Path) -> Option<Value> {
    let raw = LocalState::read(path, MAX_RECORD_BYTES)?;
    let value: Value = serde_json::from_str(&raw).ok()?;
    let object = value.as_object()?;
    let rows = FIELDS
        .into_iter()
        .map(|key| {
            let value = match object.get(key) {
                Some(value) => value.as_str()?,
                None => "",
            };
            Some((key.to_owned(), json!(value)))
        })
        .collect::<Option<Map<String, Value>>>()?;
    Some(Value::Object(rows))
}
