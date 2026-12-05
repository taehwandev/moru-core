//! owner: bounded local Live Device status log read and projection.
//! allowed imports: read-only filesystem access, Python-compatible JSON and line splitting.
//! forbidden imports: device requests, writes, subprocesses and workflow authority.
//! callers/tests: LiveDeviceReport::status, Python CLI fixtures and bounded log unit tests.
//! verification: ordered last, ready and preparing rows with no directory/symlink escapes.

use crate::{
    python_json::{InputDiagnostic, PythonJson, Value as PythonValue},
    python_text::PythonText,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs::{File, OpenOptions},
    io::{Read, Seek, SeekFrom},
    os::unix::{
        fs::OpenOptionsExt,
        io::{AsRawFd, FromRawFd},
    },
    path::Path,
};

const TAIL_BYTES: u64 = 128 * 1024;
const SAFE_FLAGS: libc::c_int =
    libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC | libc::O_NOCTTY;

#[derive(Default)]
struct StatusRows<'a> {
    last: &'a str,
    ready: Option<&'a str>,
    preparing: Option<&'a str>,
    stopped: bool,
}

pub(super) fn snapshot(project: &str) -> Option<Value> {
    let project = Path::new(project);
    if !project.is_absolute() || project.canonicalize().ok()? != project {
        return None;
    }
    let bytes = tail(open_log(project)?)?;
    // The compatibility reader applies the Python decoder on invalid UTF-8.
    project_rows(std::str::from_utf8(&bytes).ok()?)
}

fn open_log(project: &Path) -> Option<File> {
    let mut parent = OpenOptions::new()
        .read(true)
        .custom_flags(SAFE_FLAGS | libc::O_DIRECTORY)
        .open(project)
        .ok()?;
    for (name, flags) in [
        (c".moru", SAFE_FLAGS | libc::O_DIRECTORY),
        (c"live-device", SAFE_FLAGS | libc::O_DIRECTORY),
        (c"events.jsonl", SAFE_FLAGS),
    ] {
        // Hold each directory descriptor so a symlink swap cannot redirect the next open.
        let fd = unsafe { libc::openat(parent.as_raw_fd(), name.as_ptr(), flags) };
        if fd < 0 {
            return None;
        }
        parent = unsafe { File::from_raw_fd(fd) };
    }
    parent.metadata().ok()?.is_file().then_some(parent)
}

fn tail(mut file: File) -> Option<Vec<u8>> {
    let size = file.seek(SeekFrom::End(0)).ok()?;
    let start = size.saturating_sub(TAIL_BYTES);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut bytes = Vec::new();
    file.take(TAIL_BYTES + 1).read_to_end(&mut bytes).ok()?;
    if bytes.len() as u64 != size - start {
        return None;
    }
    if start > 0 {
        let first = bytes.iter().position(|&byte| byte == b'\n');
        return Some(first.map_or_else(Vec::new, |index| bytes.split_off(index + 1)));
    }
    Some(bytes)
}

fn project_rows(text: &str) -> Option<Value> {
    let mut names = HashMap::new();
    let mut devices = Vec::<StatusRows<'_>>::new();
    for (index, line) in PythonText::splitlines(text).into_iter().enumerate() {
        if index >= super::MAX_ROWS {
            return None;
        }
        let row = match PythonJson::parse_with_diagnostic(line, Some(640), None) {
            Ok(Some(row)) => row,
            Err(InputDiagnostic::Syntax(_)) => continue,
            _ => return None,
        };
        let Some(event) = row.get("event").filter(|event| event.is_object()) else {
            continue;
        };
        let name = format!(
            "{} {}",
            field(&row, "platform", "?")?,
            field(&row, "device", "?")?
        );
        let next = devices.len();
        let slot = *names.entry(name).or_insert(next);
        if slot == next {
            devices.push(StatusRows::default());
        }
        apply_row(&mut devices[slot], line, field(event, "event", "")?, event);
    }
    let projected: Vec<_> = devices
        .into_iter()
        .filter(|rows| !rows.stopped)
        .map(|rows| (rows.last, rows.ready, rows.preparing))
        .collect();
    // Return only selected original lines and let Python render their original JSON values.
    Some(json!({"devices": projected}))
}

fn field<'a>(row: &'a PythonValue, key: &str, missing: &'a str) -> Option<&'a str> {
    match row.get(key) {
        Some(value) => value.as_str(),
        None => Some(missing),
    }
}

fn apply_row<'a>(rows: &mut StatusRows<'a>, line: &'a str, kind: &str, event: &PythonValue) {
    rows.last = line;
    rows.stopped = kind == "stopped";
    if kind == "ready" {
        rows.ready = Some(line);
        rows.preparing = None;
    } else if kind == "preparing"
        || (kind == "failed"
            && event.get("reason").and_then(PythonValue::as_str) == Some("prepare"))
    {
        rows.preparing = Some(line);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_first_seen_order_and_latest_preparation_until_ready() {
        let android_start = r#"{"platform":"android","device":"A","event":{"event":"preparing"}}"#;
        let ios_start = r#"{"platform":"ios","device":"B","event":{"event":"ready"}}"#;
        let android_ready = r#"{"platform":"android","device":"A","event":{"event":"ready"}}"#;
        let ios_failed =
            r#"{"platform":"ios","device":"B","event":{"event":"failed","reason":"prepare"}}"#;
        let stopped = r#"{"platform":"ios","device":"C","event":{"event":"stopped"}}"#;
        let text = [
            android_start,
            "invalid",
            ios_start,
            android_ready,
            ios_failed,
            stopped,
        ]
        .join("\n");
        assert_eq!(
            project_rows(&text),
            Some(json!({"devices": [
                [json!(android_ready), json!(android_ready), Value::Null],
                [json!(ios_failed), json!(ios_start), json!(ios_failed)],
            ]})),
        );
    }
}
