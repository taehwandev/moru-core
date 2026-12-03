//! owner: bounded changed Markdown reads for link validation.
//! allowed imports: stdlib, libc and JSON. forbidden imports: writes, Git and gates.
//! callers/tests: agent_review_doc_references.py; test_agent_review_doc_references.py.
//! verification: confined reads with Python fallback for unsupported inputs and errors.

use serde_json::{json, Value};
use std::{
    ffi::CString,
    fs::{File, OpenOptions},
    io::Read,
    os::unix::{
        fs::OpenOptionsExt,
        io::{AsRawFd, FromRawFd},
    },
    path::Path,
};

const MAX_BYTES: u64 = 128 * 1024;
const SAFE_FLAGS: libc::c_int =
    libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC | libc::O_NOCTTY;

pub(crate) fn project(input: Value) -> Option<Value> {
    let root = Path::new(input.get("root")?.as_str()?);
    let relative = input.get("relative")?.as_str()?;
    if !root.is_absolute() || !relative.ends_with(".md") {
        return None;
    }

    let mut parent = OpenOptions::new()
        .read(true)
        .custom_flags(SAFE_FLAGS | libc::O_DIRECTORY)
        .open(root)
        .ok()?;
    let mut parts = relative.split('/').peekable();
    while let Some(part) = parts.next() {
        if matches!(part, "" | "." | "..") {
            return None;
        }
        let leaf = parts.peek().is_none();
        let name = CString::new(part).ok()?;
        let flags = SAFE_FLAGS | if leaf { 0 } else { libc::O_DIRECTORY };
        // Resolve each child against the held parent descriptor, including
        // when a path component is concurrently replaced by a symlink.
        let fd = unsafe { libc::openat(parent.as_raw_fd(), name.as_ptr(), flags) };
        if fd < 0 {
            return None;
        }
        parent = unsafe { File::from_raw_fd(fd) };
    }

    let metadata = parent.metadata().ok()?;
    if !metadata.is_file() || metadata.len() > MAX_BYTES {
        return None;
    }
    let mut text = String::new();
    let count = parent.take(MAX_BYTES + 1).read_to_string(&mut text).ok()?;
    if count as u64 > MAX_BYTES {
        return None;
    }
    // Match Python's universal newlines. Invalid UTF-8 and I/O errors use
    // the original decoder and diagnostic on the Python fallback path.
    Some(json!({"text": text.replace("\r\n", "\n").replace('\r', "\n")}))
}
