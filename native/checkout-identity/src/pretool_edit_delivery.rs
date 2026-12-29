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
    checked(dir, payload, core, None)
}

impl super::adopted::Claim<'_> {
    pub(super) fn deliver(&self, dir: &Path, payload: &Value, core: bool) -> Option<()> {
        checked(dir, payload, core, Some(self))
    }
}

fn checked(
    dir: &Path,
    payload: &Value,
    core: bool,
    claim: Option<&super::adopted::Claim<'_>>,
) -> Option<()> {
    let confirm = || claim.map_or(Some(()), |c| c.confirm());
    let transcript = match payload.get("transcript_path") {
        Some(value) => {
            let path = Path::new(value.as_str()?);
            State::safe_path(Path::new("/"), path)?;
            Some(path)
        }
        None => None,
    };
    if core {
        return confirm();
    }
    let _lock = super::lock(&dir.join("required-docs-delivered.json.lock"))?;
    let prepared = plan(dir, transcript, claim.is_some())?;
    confirm()?;
    if let Some(prepared) = prepared {
        // Existing non-checkpoint callers treat delivery errors as best effort.
        let _ = prepared.write();
    }
    Some(())
}

struct Words {
    directory: fs::File,
    bytes: String,
}

impl super::run::Admission {
    // The caller holds the delivery lock separately on each visit. Rebuild
    // the offset from current bytes before matching the read-only preview.
    pub(super) fn offset(&self, payload: &Value) -> Option<(String, impl FnOnce() -> Option<()>)> {
        let path = Path::new(payload.get("transcript_path")?.as_str()?);
        State::safe_path(Path::new("/"), path)?;
        let words = plan(&self.directory, Some(path), true)??;
        Some((words.bytes.clone(), move || words.write()))
    }
}

impl Words {
    fn write(&self) -> Option<()> {
        AtomicSibling::InheritUmask
            .replace(
                &self.directory,
                c"compaction-user-words.json.tmp",
                c"compaction-user-words.json",
                self.bytes.as_bytes(),
            )
            .ok()
    }
}

fn plan(dir: &Path, transcript: Option<&Path>, bound: bool) -> Option<Option<Words>> {
    let file = dir.join("required-docs-delivered.json");
    let marker: Value = serde_json::from_str(&State::read(&file, 65536)?).ok()?;
    let docs = marker["transcript_bytes"].as_u64()?;
    if marker["redeliveries"].as_u64()? > 3
        || !marker["delivered"].as_array()?.iter().all(Value::is_string)
    {
        return None;
    }
    let Some(path) = transcript else {
        (docs == 0).then_some(())?;
        return Some(None);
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
    let answered = state["answered"].as_u64()?;
    let boundaries = state["boundaries"].as_u64()?;
    let keys = ["offset", "boundaries", "answered", "words", "before"];
    if !state.as_object()?.keys().eq(keys)
        || answered > boundaries
        || (answered < boundaries && (!bound || !state["before"].as_array()?.is_empty()))
        || !state["words"].as_array()?.iter().all(Value::is_string)
        || !state["before"].as_array()?.iter().all(Value::is_string)
        || PythonJson::render(&state.clone().into(), false, false)? != text
    {
        return None;
    }
    let limit = if bound { 8 * 1024 * 1024 } else { 512 * 1024 };
    state["offset"] = scan(path, docs, offset, limit)?.into();
    let bytes = PythonJson::render(&state.into(), false, false)?;
    Some(Some(Words { directory, bytes }))
}

fn scan(path: &Path, docs: u64, offset: u64, limit: u64) -> Option<u64> {
    let mut file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    let start = docs.min(offset);
    let size = meta.len();
    if !meta.is_file() || size < docs.max(offset) || size - start > limit {
        return None;
    }
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut tail = String::new();
    file.take(limit + 1).read_to_string(&mut tail).ok()?;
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
