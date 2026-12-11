//! owner: read-only repair binding selection over the lesson inbox.
//! allowed imports: LocalState, std, sha2 and JSON.
//! forbidden imports: locks, promotion, file writes, gates and network.
//! callers/tests: completion probe, agent_lesson_files, test_agent_lesson_promotion.
//! verification: opaque key matches, byte-bound selections and concurrent changes.
use crate::callback_state::LocalState;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Component, Path};

fn opaque(value: &str) -> bool {
    value.len() == 16
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub(super) fn select(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let key = payload.get("key")?.as_str()?;
    let ids = payload.get("ids")?.as_array()?;
    if payload.as_object()?.len() != 3
        || !root.is_absolute()
        || root.components().any(|part| part == Component::ParentDir)
        || !opaque(key)
        || !(1..=1024).contains(&ids.len())
    {
        return None;
    }
    let directory = root.join("lessons/inbox");
    LocalState::safe_path(Path::new("/"), &directory)?;
    let mut matches = Vec::new();
    let mut previous = "";
    for (index, item) in ids.iter().enumerate() {
        let id = item.as_str()?;
        if !opaque(id) || id <= previous {
            return None;
        }
        previous = id;
        let text = LocalState::read(&directory.join(format!("{id}.json")), 32768)?;
        let entry: Value = serde_json::from_str(&text).ok()?;
        if entry.get("lesson_id")?.as_str()? != id {
            return None;
        }
        if entry
            .get("occurrence_keys")?
            .as_array()?
            .iter()
            .any(|value| value.as_str() == Some(key))
        {
            matches.push((index, format!("{:x}", Sha256::digest(text.as_bytes()))));
        }
    }
    Some(json!({"matches": matches}))
}
