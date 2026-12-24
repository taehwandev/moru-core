//! owner: durable review journal runtime/request binding, validation, and atomic sibling writes.
//! allowed imports: serde_json, sha2, libc file flags, std filesystem, IO and Unix metadata.
//! forbidden imports: subprocesses, network, provider SDKs, and workflow gate writes.
//! callers/tests: scripts/agent_review_journal.py and tests/test_agent_review_journal.py.
//! verification: streaming runtime SHA-256, binding mismatch checks, event cap, and atomic replace.

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_EVENTS: usize = 2048;
const MAX_PROMPT_BYTES: usize = 512 * 1024;
const MAX_JOURNAL_BYTES: usize = 512 * 1024;

pub(super) struct ReviewJournalState;

impl ReviewJournalState {
    pub(super) fn binding(payload: &Value) -> Option<Value> {
        let map = payload.as_object()?;
        if map.len() != 4 {
            return None;
        }
        let output = map.get("output")?.as_str()?;
        let project = map.get("project")?.as_str()?;
        // Older callers still supply a prompt. New callers send only its UTF-8 digest.
        let request_digest = match (map.get("request_digest"), map.get("prompt")) {
            (Some(Value::String(hex)), None)
                if hex.len() == 64
                    && hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) =>
            {
                hex.clone()
            }
            (None, Some(Value::String(prompt))) if prompt.len() <= MAX_PROMPT_BYTES => {
                format!("{:x}", Sha256::digest(prompt.as_bytes()))
            }
            _ => return None,
        };
        let executable = map.get("executable")?.as_str()?;
        if output.is_empty()
            || project.is_empty()
            || executable.is_empty()
            || output.contains('\0')
            || project.contains('\0')
            || executable.contains('\0')
        {
            return None;
        }
        let runtime = match fs::canonicalize(executable) {
            Ok(p) => p,
            Err(_) => return None,
        };
        let runtime_digest = hash_file_streaming(&runtime)?;
        let project_resolved = fs::canonicalize(project).ok()?;
        let binding = json!({
            "project": project_resolved.to_string_lossy(),
            "request_digest": request_digest,
            "runtime_path": runtime.to_string_lossy(),
            "runtime_digest": runtime_digest,
        });
        let output_path = Path::new(output);
        let file = match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(output_path)
        {
            Ok(file) => file,
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                return Some(json!({"ok": true, "binding": binding, "exists": false, "state": {}}));
            }
            Err(_) => return None,
        };
        if !file.metadata().ok()?.is_file() {
            return None;
        }
        let mut raw = Vec::new();
        file.take(MAX_JOURNAL_BYTES as u64 + 1)
            .read_to_end(&mut raw)
            .ok()?;
        if raw.len() > MAX_JOURNAL_BYTES {
            return None;
        }
        let existing: Value = match serde_json::from_slice(&raw) {
            Ok(v) => v,
            Err(_) => return None,
        };
        let Some(state_obj) = existing.as_object() else {
            return Some(json!({"ok": false, "error": "invalid_review_record"}));
        };
        let bind_obj = binding.as_object()?;
        for key in ["runtime_path", "runtime_digest"] {
            if state_obj.get(key) != bind_obj.get(key) {
                return Some(json!({"ok": false, "error": "review_runtime_changed"}));
            }
        }
        for (key, expected) in bind_obj {
            if state_obj.get(key) != Some(expected) {
                return Some(json!({"ok": false, "error": "review_inputs_changed"}));
            }
        }
        Some(json!({"ok": true, "binding": binding, "exists": true, "state": existing}))
    }

    pub(super) fn update(payload: &Value) -> Option<Result<Value, ()>> {
        let map = payload.as_object()?;
        if map.len() != 5 && !(map.len() == 6 && map.get("private_mode")?.as_u64()? == 0o600) {
            return None;
        }
        let path_str = map.get("path")?.as_str()?;
        if path_str.is_empty() || path_str.contains('\0') {
            return None;
        }
        let mut state = map.get("state")?.as_object()?.clone();
        let mut patch = map.get("patch")?.as_object()?.clone();
        let binding = map.get("binding")?.as_object()?;
        let updated_at = map.get("updated_at")?;
        if !updated_at.is_number() {
            return None;
        }

        if let Some(ev_val) = patch.remove("_event") {
            if !ev_val.is_null() && ev_val != Value::Bool(false) && ev_val.as_str() != Some("") {
                let event_type = ev_val.as_str()?;
                let events_val = state
                    .entry("events".to_string())
                    .or_insert_with(|| Value::Array(Vec::new()));
                let Some(events) = events_val.as_array_mut() else {
                    return Some(Ok(
                        json!({"ok": false, "error": "review_trace_full_or_invalid"}),
                    ));
                };
                if events.len() >= MAX_EVENTS {
                    return Some(Ok(
                        json!({"ok": false, "error": "review_trace_full_or_invalid"}),
                    ));
                }
                let mut event = Map::new();
                event.insert(
                    "event_type".to_string(),
                    Value::String(event_type.to_string()),
                );
                if event_type == "review.finished" {
                    let status = patch.get("status")?.clone();
                    event.insert("status".to_string(), status);
                }
                events.push(Value::Object(event));
            }
        }

        for (k, v) in patch {
            state.insert(k, v);
        }
        for (k, v) in binding {
            state.insert(k.clone(), v.clone());
        }
        state.insert("updated_at".to_string(), updated_at.clone());

        let state_val = Value::Object(state);
        let encoded = match serde_json::to_vec(&state_val) {
            Ok(bytes) => bytes,
            Err(_) => return None,
        };
        let target = Path::new(path_str);
        if write_atomic_sibling(target, &encoded).is_err() {
            return Some(Err(()));
        }
        Some(Ok(json!({"ok": true, "state": state_val})))
    }
}

fn hash_file_streaming(path: &Path) -> Option<String> {
    let mut file = File::open(path).ok()?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 64 * 1024];
    loop {
        let n = file.read(&mut buf).ok()?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Some(format!("{:x}", hasher.finalize()))
}

fn write_atomic_sibling(target: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let parent = target.parent().ok_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "missing parent directory")
    })?;
    let name = target
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("review.json");
    let pid = std::process::id();
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    for attempt in 0u32..32 {
        let tmp_path = parent.join(format!("{name}.{pid}.{nanos}.{attempt}.tmp"));
        match OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp_path)
        {
            Ok(mut file) => {
                let res = file
                    .write_all(bytes)
                    .and_then(|_| file.sync_all())
                    .and_then(|_| fs::rename(&tmp_path, target));
                if res.is_err() {
                    let _ = fs::remove_file(&tmp_path);
                }
                return res;
            }
            Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(err) => return Err(err),
        }
    }
    Err(std::io::Error::new(
        std::io::ErrorKind::AlreadyExists,
        "temp file collision",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn private_writes_and_digest_only_bindings_match_legacy_requests() {
        let dir = std::env::temp_dir().join(format!("moru-journal-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("record.json");
        let exe = dir.join("fake");
        fs::write(&exe, b"fixture").unwrap();
        let legacy = json!({"output": path, "project": dir, "prompt": "검토", "executable": exe});
        let mut compact = json!({"output": path, "project": dir, "executable": exe,
            "request_digest": format!("{:x}", Sha256::digest("검토".as_bytes()))});
        let initial = ReviewJournalState::binding(&compact).unwrap();
        assert_eq!(initial["exists"], false);
        assert_eq!(ReviewJournalState::binding(&legacy), Some(initial.clone()));
        let mut update = json!({"path": path, "state": {}, "binding": initial["binding"],
            "patch": {"status":"running"}, "updated_at": 1, "private_mode": 420});
        assert!(ReviewJournalState::update(&update).is_none());
        assert!(!path.exists());
        update["private_mode"] = json!(0o600_u32);
        for _ in 0..2 {
            let reply = ReviewJournalState::update(&update).unwrap().unwrap();
            assert_eq!(
                fs::metadata(&path).unwrap().permissions().mode() & 0o777,
                0o600
            );
            assert_eq!(
                ReviewJournalState::binding(&compact).unwrap()["state"],
                reply["state"]
            );
            update.as_object_mut().unwrap().remove("private_mode");
        }
        fs::write(&path, vec![b' '; MAX_JOURNAL_BYTES + 1]).unwrap();
        assert!(ReviewJournalState::binding(&compact).is_none());
        fs::remove_file(&path).unwrap();
        compact["request_digest"] = json!("not a digest");
        assert!(ReviewJournalState::binding(&compact).is_none());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn enforces_event_limit_before_disk_write() {
        let full_events: Vec<Value> = (0..MAX_EVENTS)
            .map(|_| json!({"event_type": "x"}))
            .collect();
        let res = ReviewJournalState::update(&json!({
            "path": "/nonexistent/review.json",
            "state": {"events": full_events},
            "patch": {"_event": "review.finished", "status": "ok"},
            "binding": {"project": "/p"},
            "updated_at": 1.0,
        }))
        .unwrap()
        .unwrap();
        assert_eq!(
            res,
            json!({"ok": false, "error": "review_trace_full_or_invalid"})
        );
    }
}
