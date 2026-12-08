//! owner: page verification fingerprint; allowed imports: filesystem reads, SHA-256 and JSON;
//! forbidden imports: browser, network, subprocess and state writes;
//! callers/tests: guarded completion probe and page verifier caller fixtures;
//! verification: exact cached digest format and decline to the Python fallback.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{ErrorKind, Read};
use std::path::{Path, PathBuf};

const FILE_LIMIT: u64 = 4_000_000;
const TOTAL_LIMIT: u64 = 64 * 1024 * 1024;
const ENTRY_LIMIT: usize = 4096;

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let input = payload.as_object()?;
    if input.len() != 2 {
        return None;
    }
    let project = Path::new(input.get("project")?.as_str()?);
    let build_root = input.get("build_root")?.as_str()?;
    if !project.is_absolute() || !matches!(build_root, "dist" | "build" | "out") {
        return None;
    }
    let project = project.canonicalize().ok()?;
    let dist = project.join(build_root);
    if !fs::symlink_metadata(dist.join("index.html"))
        .ok()?
        .is_file()
    {
        return None;
    }

    let mut digest = Sha256::new();
    let mut entries_left = ENTRY_LIMIT;
    let mut bytes_left = TOTAL_LIMIT;
    let mut bytes = Vec::new();
    for root in [dist, project.join("src")] {
        for path in sorted_files(root, &mut entries_left)? {
            let metadata = fs::symlink_metadata(&path).ok()?;
            if !metadata.is_file() {
                return None;
            }
            let size = metadata.len();
            if size >= FILE_LIMIT {
                continue;
            }
            bytes_left = bytes_left.checked_sub(size)?;
            bytes.clear();
            File::open(&path)
                .ok()?
                .take(size + 1)
                .read_to_end(&mut bytes)
                .ok()?;
            if bytes.len() as u64 != size {
                return None;
            }
            digest.update(path.strip_prefix(&project).ok()?.to_str()?.as_bytes());
            digest.update(&bytes);
        }
    }
    Some(json!({"fingerprint": format!("{:x}", digest.finalize())}))
}

fn sorted_files(root: PathBuf, entries_left: &mut usize) -> Option<Vec<PathBuf>> {
    match fs::symlink_metadata(&root) {
        Ok(metadata) if metadata.is_dir() => {}
        Ok(metadata) if !metadata.file_type().is_symlink() => return Some(Vec::new()),
        Err(error) if error.kind() == ErrorKind::NotFound => return Some(Vec::new()),
        _ => return None,
    }
    let mut files = Vec::new();
    let mut dirs = vec![root];
    while let Some(dir) = dirs.pop() {
        for entry in fs::read_dir(dir).ok()? {
            *entries_left = entries_left.checked_sub(1)?;
            let entry = entry.ok()?;
            let kind = entry.file_type().ok()?;
            if kind.is_dir() {
                dirs.push(entry.path());
            } else if kind.is_file() {
                files.push(entry.path());
            } else if kind.is_symlink() {
                return None;
            }
        }
    }
    // pathlib sorts complete path components, not the joined string.
    files.sort_unstable_by(|a, b| a.components().cmp(b.components()));
    Some(files)
}
