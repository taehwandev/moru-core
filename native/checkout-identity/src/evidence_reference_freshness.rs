//! Owner: snapshot freshness of already admitted continuation references.
//! Allowed: no-follow descriptors, SHA-256, and bounded reads. Forbidden:
//! writes, executing files, and authorization decisions. Callers/tests:
//! agent_evidence_references and its no-I/O, malformed and freshness fixtures.

use crate::atomic_sibling::AtomicSibling;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    ffi::CString,
    fs::{File, Metadata},
    io::{self, Read},
    os::unix::fs::MetadataExt,
    path::Path,
};

const MAX_BYTES: u64 = 16 * 1024 * 1024;

pub(super) fn check(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if rows.is_empty() || rows.len() > 4 {
        return None;
    }
    let partial = payload.get("partial") == Some(&Value::Bool(true));
    let requests = rows
        .iter()
        .map(|row| {
            let [path, digest] = row.as_array()?.as_slice() else {
                return None;
            };
            let path = path.as_str()?.strip_prefix('/')?;
            let digest = digest.as_str()?;
            if path.is_empty()
                || path.chars().count() >= 512
                || path.split('/').any(|part| matches!(part, "" | "." | ".."))
                || !path.bytes().all(|byte| {
                    (partial && !byte.is_ascii() || (32..=126).contains(&byte))
                        && byte != b':'
                        && byte != b'\\'
                })
                || digest.len() != 64
                || !digest
                    .bytes()
                    .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
            {
                return None;
            }
            Some((Path::new(row[0].as_str()?), digest))
        })
        .collect::<Option<Vec<_>>>()?;
    let statuses: Vec<_> = requests
        .into_iter()
        .map(|(path, digest)| {
            // Unicode admission belongs to Python. Never open such paths here.
            if !path.as_os_str().as_encoded_bytes().is_ascii() {
                return None;
            }
            Some(match inspect(path, digest) {
                Ok(status) => status,
                Err(error) => match error.raw_os_error() {
                    Some(libc::ENOENT) => "missing",
                    Some(libc::ELOOP) | Some(libc::ENOTDIR) => "unsafe",
                    _ => "unreadable",
                },
            })
        })
        .collect();
    Some(json!({"statuses": statuses}))
}

fn open(path: &Path) -> io::Result<File> {
    let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
    let directory = AtomicSibling::open_directory_result(path.parent().ok_or_else(invalid)?)?;
    let name = CString::new(
        path.file_name()
            .and_then(|part| part.to_str())
            .ok_or_else(invalid)?,
    )
    .map_err(|_| invalid())?;
    AtomicSibling::open_relative_result(&directory, &name, libc::O_RDONLY)
}

fn inspect(path: &Path, expected: &str) -> io::Result<&'static str> {
    let mut file = open(path)?;
    let before = file.metadata()?;
    if !before.is_file() {
        return Ok("unsafe");
    }
    if before.len() > MAX_BYTES {
        return Ok("oversized");
    }
    let mut reader = file.by_ref().take(MAX_BYTES + 1);
    let mut digest = Sha256::new();
    let mut total = 0u64;
    let mut buffer = [0; 65536];
    loop {
        let size = reader.read(&mut buffer)?;
        if size == 0 {
            break;
        }
        total += size as u64;
        if total > MAX_BYTES {
            return Ok("oversized");
        }
        digest.update(&buffer[..size]);
    }
    let after = file.metadata()?;
    if signature(&before) != signature(&after)
        || total != after.len()
        || signature(&open(path)?.metadata()?) != signature(&after)
    {
        return Ok("changed");
    }
    Ok(if format!("{:x}", digest.finalize()) == expected {
        "match"
    } else {
        "changed"
    })
}

fn signature(meta: &Metadata) -> (u64, u64, u32, u64, i64, i64, i64, i64) {
    (
        meta.dev(),
        meta.ino(),
        meta.mode(),
        meta.len(),
        meta.mtime(),
        meta.mtime_nsec(),
        meta.ctime(),
        meta.ctime_nsec(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_rows_require_opt_in_and_stay_unopened() {
        let mut input = json!({"rows":[["/증빙", "a".repeat(64)]]});
        assert!(check(&input).is_none());
        input["partial"] = json!(true);
        assert_eq!(check(&input), Some(json!({"statuses":[null]})));
        input["rows"][0][0] = json!("/증빙/../escape");
        assert!(check(&input).is_none());
    }
}
