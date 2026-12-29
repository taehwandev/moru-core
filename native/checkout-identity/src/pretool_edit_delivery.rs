//! owner: settled edit delivery and compaction offset;
//! allowed imports: local guards, atomic_sibling, std, serde_json, libc;
//! forbidden imports: note delivery, subprocesses; callers/tests: pretool_edit, agy_hook_session, test_native_pretool_edits;
//! verification: locked marker parity and replay before any pending delivery.
use super::{absent, records::Record, State};
use crate::{atomic_sibling::AtomicSibling, python_json::PythonJson};
use serde_json::Value;
use std::{
    fs,
    io::{Read, Seek, SeekFrom},
    os::unix::fs::OpenOptionsExt,
    path::Path,
};

pub(crate) fn settled(dir: &Path, payload: &Value, core: bool) -> Option<()> {
    let transcript = match payload.get("transcript_path") {
        Some(value) => {
            let path = Path::new(value.as_str()?);
            State::safe_path(Path::new("/"), path)?;
            Some(path)
        }
        None => None,
    };
    if core {
        return Some(());
    }
    let _lock = super::lock(&dir.join("required-docs-delivered.json.lock"))?;
    let file = dir.join("required-docs-delivered.json");
    let marker: Value = serde_json::from_str(&State::read(&file, 65536)?).ok()?;
    let docs = marker["transcript_bytes"].as_u64()?;
    if marker["redeliveries"].as_u64()? > 3
        || !marker["delivered"].as_array()?.iter().all(Value::is_string)
    {
        return None;
    }
    let Some(path) = transcript else {
        return (docs == 0).then_some(());
    };
    let directory = Record::writable_directory(dir)?;
    absent(&dir.join("compaction-user-words.json.tmp"))?;
    let words = dir.join("compaction-user-words.json");
    let text = if absent(&words).is_some() {
        r#"{"offset": 0, "boundaries": 0, "answered": 0, "words": [], "before": []}"#.to_owned()
    } else {
        Record::existing(&words)?
    };
    let mut state: Value = serde_json::from_str(&text).ok()?;
    let offset = state["offset"].as_u64()?;
    let keys = ["offset", "boundaries", "answered", "words", "before"];
    if !state.as_object()?.keys().eq(keys)
        || state["answered"].as_u64()? != state["boundaries"].as_u64()?
        || !state["words"].as_array()?.iter().all(Value::is_string)
        || !state["before"].as_array()?.iter().all(Value::is_string)
        || PythonJson::render(&state.clone().into(), false, false)? != text
    {
        return None;
    }
    state["offset"] = scan(path, docs, offset)?.into();
    let bytes = PythonJson::render(&state.into(), false, false)?;
    // Like user_words_note, an OS error during replacement is best effort.
    let _ = AtomicSibling::InheritUmask.replace(
        &directory,
        c"compaction-user-words.json.tmp",
        c"compaction-user-words.json",
        bytes.as_bytes(),
    );
    Some(())
}

fn scan(path: &Path, docs: u64, offset: u64) -> Option<u64> {
    const MAX_TAIL: u64 = 512 * 1024;
    let mut file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    let start = docs.min(offset);
    let size = meta.len();
    if !meta.is_file() || size < docs.max(offset) || size - start > MAX_TAIL {
        return None;
    }
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut tail = String::new();
    file.take(MAX_TAIL + 1).read_to_string(&mut tail).ok()?;
    if tail.len() as u64 != size - start
        || (!tail.is_empty() && !tail.ends_with('\n'))
        || [r#""compacted""#, r#""compact_boundary""#, r#""CHECKPOINT""#]
            .iter()
            .any(|hint| tail.contains(hint))
    {
        return None;
    }
    let added = tail.get((offset - start) as usize..)?;
    for line in added.lines() {
        if [
            r#""user""#,
            r#""user_message""#,
            r#""USER_INPUT""#,
            r#""queued_command""#,
        ]
        .iter()
        .any(|hint| line.contains(hint))
        {
            let row: Value = serde_json::from_str(line).ok()?;
            if row["type"] != "user"
                || !row["message"]["content"]
                    .as_array()?
                    .iter()
                    .any(|part| part["type"] == "tool_result")
            {
                return None;
            }
        }
    }
    Some(size)
}
