//! Owner: skill retention reporting. Allowed imports: std, JSON and path guard.
//! Forbidden: state writes, record reads and deletion.
//! Callers/tests: agent_skill_retention and the registry-read probe.
use crate::callback_state::LocalState;
use serde_json::{json, Map, Value};
use std::{
    fs, io,
    os::unix::ffi::OsStrExt,
    path::{Component, Path},
};

pub(super) fn read(payload: &Value) -> Option<Value> {
    let directory = Path::new(payload.get("directory")?.as_str()?);
    if !directory.is_absolute()
        || directory.file_name()? != "skill-learning"
        || directory
            .components()
            .any(|part| part == Component::ParentDir)
    {
        return None;
    }
    let mut counts = Map::new();
    for (key, folder) in [
        ("observations", "observations"),
        ("review_ready", "review-queue"),
        ("staged", "staged"),
        ("completed", "completed"),
        ("drafts", "drafts"),
    ] {
        let path = directory.join(folder);
        LocalState::safe_path(Path::new("/"), &path)?;
        counts.insert(key.into(), json!(count(&path)?));
    }
    Some(Value::Object(counts))
}

fn count(directory: &Path) -> Option<usize> {
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Some(0),
        Err(_) => return None,
    };
    let mut count = 0;
    for entry in entries {
        let entry = entry.ok()?;
        if entry.file_name().as_bytes().ends_with(b".json") {
            match fs::metadata(entry.path()) {
                Ok(metadata) => count += usize::from(metadata.is_file()),
                Err(err) if err.kind() == io::ErrorKind::NotFound => {}
                Err(_) => return None,
            }
        }
    }
    Some(count)
}
