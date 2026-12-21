//! owner: bounded changed Markdown reads for link and frontmatter validation.
//! allowed imports: Python text compatibility, stdlib, libc and JSON. forbidden imports: writes, Git and gates.
//! callers/tests: agent_review_doc_references.py; test_agent_review_doc_references.py.
//! verification: confined reads with Python fallback for unsupported inputs and errors.

use crate::python_text::PythonText;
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
    let paths = if batch {
        input.get("paths")?.as_array()?.as_slice()
    } else {
        std::slice::from_ref(input.get("relative")?)
    };
    if !root.is_absolute() || paths.len() > MAX_BATCH_PATHS {
        return None;
    }
    let selection = input.get("headers");
    if let Some(mask) = selection {
        let mask = mask.as_array()?;
        if mask.len() != paths.len() || !mask.iter().all(Value::is_boolean) {
            return None;
        }
    }
    // In the worst case each source byte takes six JSON wire bytes.
    let mut remaining = MAX_BYTES;
    let mut texts = Vec::with_capacity(paths.len());
    let mut headers = Vec::new();
    for (index, path) in paths.iter().enumerate() {
        let path = path.as_str()?;
        let text = read(root, path, remaining);
        if let Some(value) = &text {
            remaining -= value.len() as u64;
        }
        if let Some(mask) = selection {
            headers.push(if mask[index].as_bool()? {
                text.as_deref().and_then(header_spans)
            } else {
                None
            });
        }
        texts.push(text);
    }
    let mut result = if batch {
        json!({"texts": texts})
    } else {
        json!({"text": texts.pop()??})
    };
    if selection.is_some() {
        result["headers"] = json!(headers);
    }
    Some(result)
}

// Read normalizes CRLF. Every remaining splitlines separator occupies one
// Python string position, including separators encoded with multiple bytes.
fn header_spans(text: &str) -> Option<[Option<(usize, usize)>; 3]> {
    let (header, _) = text.strip_prefix("---\n")?.split_once("\n---\n")?;
    if header.contains("\r\n") {
        return None;
    }
    let mut fields = [None; 3];
    let mut start = 4;
    for line in PythonText::splitlines(header) {
        let end = start + line.chars().count();
        start = end + 1;
        let Some((name, value)) = line.split_once(':') else {
            continue;
        };
        let field = match name.trim_end_matches(PythonText::whitespace) {
            "keyflow_id" => 0,
            "status" => 1,
            "type" => 2,
            _ => continue,
        };
        let value = value
            .trim_start_matches(PythonText::whitespace)
            .trim_start_matches(['"', '\'']);
        let offset = end - value.chars().count();
        let length = value
            .trim_end_matches(PythonText::whitespace)
            .trim_end_matches(['"', '\''])
            .chars()
            .count();
        fields[field] = Some((offset, offset + length));
    }
    Some(fields)
}

#[cfg(test)]
#[path = "doc_reference_header_tests.rs"]
mod header_tests;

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
    let mut bytes = Vec::with_capacity(metadata.len() as usize);
    let count = parent.take(max_bytes + 1).read_to_end(&mut bytes).ok()?;
    if count as u64 > max_bytes {
        return None;
    }
    // Path.read_text(errors="replace") decodes before universal newlines.
    // A replacement may occupy more bytes than the invalid input sequence.
    let decoded = String::from_utf8_lossy(&bytes);
    let text = decoded.replace("\r\n", "\n").replace('\r', "\n");
    (text.len() as u64 <= max_bytes).then_some(text)
}
