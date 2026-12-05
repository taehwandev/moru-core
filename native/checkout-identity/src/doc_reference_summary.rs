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
const MAX_BATCH_PATHS: usize = 64;
const SAFE_FLAGS: libc::c_int =
    libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC | libc::O_NOCTTY;

pub(crate) fn project(input: Value, batch: bool) -> Option<Value> {
    let root = Path::new(input.get("root")?.as_str()?);
    if batch {
        return project_batch(root, input.get("paths")?.as_array()?);
    }
    let relative = input.get("relative")?.as_str()?;
    read(root, relative, MAX_BYTES).map(|text| json!({"text": text}))
}

fn project_batch(root: &Path, paths: &[Value]) -> Option<Value> {
    if !root.is_absolute() || paths.len() > MAX_BATCH_PATHS {
        return None;
    }
    // In the worst case each source byte takes six JSON wire bytes.
    let mut remaining = MAX_BYTES;
    let mut texts = Vec::with_capacity(paths.len());
    for path in paths {
        let path = path.as_str()?;
        let text = read(root, path, remaining);
        if let Some(value) = &text {
            remaining -= value.len() as u64;
        }
        texts.push(text);
    }
    Some(json!({"texts": texts}))
}

fn read(root: &Path, relative: &str, max_bytes: u64) -> Option<String> {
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
    if !metadata.is_file() || metadata.len() > max_bytes {
        return None;
    }
    let mut text = String::new();
    let count = parent.take(max_bytes + 1).read_to_string(&mut text).ok()?;
    if count as u64 > max_bytes {
        return None;
    }
    // Match Python's universal newlines. Invalid UTF-8 and I/O errors use
    // the original decoder and diagnostic on the Python fallback path.
    Some(text.replace("\r\n", "\n").replace('\r', "\n"))
}
