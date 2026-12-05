//! owner: bounded, read-only candidate history for global lesson recording;
//! allowed imports: local read guards, filesystem metadata and JSON;
//! forbidden imports: locks, changes to lessons, runtime decisions, and network;
//! callers/tests: registry read, agent_lesson_files.py and lesson-store fixtures;
//! verification: legacy candidate order, promoted fallback and bounded key history.

use crate::callback_state::LocalState;
use serde_json::{json, Value};
use std::{collections::HashSet, fs, path::Path};

const MAX_ENTRIES: usize = 8192;
const MAX_CANDIDATES: usize = 32;
const MAX_RECORD_BYTES: u64 = 32 * 1024;

pub(super) fn read(input: &Value) -> Option<Value> {
    let root = Path::new(input.get("root")?.as_str()?);
    let id = input.get("id")?.as_str()?;
    let recent_key = input.get("key")?.as_str()?;
    let limit = usize::try_from(input.get("limit")?.as_u64()?).ok()?;
    if input.as_object()?.len() != 4
        || !root.is_absolute()
        || !hex_id(id)
        || (!recent_key.is_empty() && !hex_id(recent_key))
        || !(1..=128).contains(&limit)
    {
        return None;
    }
    let root = root.join("lessons");
    LocalState::safe_path(Path::new("/"), &root)?;
    let inbox = candidates(&root.join("inbox"), id)?;
    let promoted = candidates(&root.join("promoted"), id)?;
    let baseline = if inbox.is_empty() { &promoted } else { &inbox };
    let (keys, repeated) = occurrence_keys(baseline, recent_key, limit)?;
    Some(json!({"inbox": inbox, "promoted": promoted, "keys": keys, "repeated": repeated}))
}

fn hex_id(value: &str) -> bool {
    (16..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn candidates(directory: &Path, id: &str) -> Option<Vec<(String, Value)>> {
    if LocalState::absent_dir(directory)? {
        return Some(Vec::new());
    }
    let exact = format!("{id}.json");
    let suffix = format!("-{exact}");
    let mut names = Vec::new();
    for (index, entry) in fs::read_dir(directory).ok()?.enumerate() {
        if index == MAX_ENTRIES {
            return None;
        }
        let name = entry.ok()?.file_name().into_string().ok()?;
        if name == exact || name.ends_with(&suffix) {
            names.push(name);
            if names.len() > MAX_CANDIDATES {
                return None;
            }
        }
    }
    names.sort_unstable();
    let mut matched = Vec::new();
    for name in names {
        let text = LocalState::read(&directory.join(&name), MAX_RECORD_BYTES)?;
        let row: Value = serde_json::from_str(&text).ok()?;
        let object = row.as_object()?;
        if object.get("lesson_id").and_then(Value::as_str) == Some(id) {
            if !integer_json(&row) {
                return None;
            }
            matched.push((name, row));
        }
    }
    Some(matched)
}

fn integer_json(value: &Value) -> bool {
    match value {
        Value::Number(number) => number.is_i64() || number.is_u64(),
        Value::Array(items) => items.iter().all(integer_json),
        Value::Object(items) => items.values().all(integer_json),
        _ => true,
    }
}

fn occurrence_keys<'a>(
    baseline: &'a [(String, Value)],
    recent_key: &'a str,
    limit: usize,
) -> Option<(Vec<&'a str>, bool)> {
    let mut known = HashSet::new();
    let mut ordered = Vec::new();
    for (_, row) in baseline {
        if let Some(keys) = row.get("occurrence_keys") {
            for key in keys.as_array()? {
                if let Some(key) = key.as_str().filter(|key| !key.is_empty()) {
                    if known.insert(key) {
                        ordered.push(key);
                    }
                }
            }
        }
    }
    // The caller determines duplication from the previous bounded history.
    let start = ordered.len().saturating_sub(limit);
    let repeated = if recent_key.is_empty() {
        !baseline.is_empty()
    } else {
        ordered[start..].contains(&recent_key)
    };
    if !recent_key.is_empty() && !known.contains(recent_key) {
        ordered.push(recent_key);
    }
    let start = ordered.len().saturating_sub(limit);
    Some((ordered.split_off(start), repeated))
}
