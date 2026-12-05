//! owner: bounded nested Gradle commonMain marker observation.
//! allowed imports: std directory metadata and serde_json.
//! forbidden imports: source content, writes, routing authority, and process execution.
//! callers/tests: workflow_platform_inference.py and platform route fixtures.
//! verification: exact nested marker depth and explicit compatibility fallbacks.

use serde_json::{json, Value};
use std::{fs, io::ErrorKind, path::Path};

const MODULE_DEPTH: u8 = 4;
const ENTRY_LIMIT: usize = 16_384;

pub(super) fn has_nested_common_main(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    if !root.is_absolute() {
        return None;
    }
    let shared = root.canonicalize().ok()?.join("shared");
    if !directory(&shared)? {
        return Some(json!({"found": false}));
    }
    let mut remaining = ENTRY_LIMIT;
    let found = scan_modules(&shared, MODULE_DEPTH, &mut remaining)?;
    Some(json!({"found": found}))
}

fn scan_modules(parent: &Path, depth: u8, remaining: &mut usize) -> Option<bool> {
    for entry in fs::read_dir(parent).ok()? {
        *remaining = remaining.checked_sub(1)?;
        let entry = entry.ok()?;
        let kind = entry.file_type().ok()?;
        if kind.is_symlink() {
            return None;
        }
        if !kind.is_dir() {
            continue;
        }
        let module = entry.path();
        if module.canonicalize().ok()? != module {
            return None;
        }
        let source = module.join("src");
        if directory(&source)? && directory(&source.join("commonMain"))? {
            return Some(true);
        }
        if depth > 1 && scan_modules(&module, depth - 1, remaining)? {
            return Some(true);
        }
    }
    Some(false)
}

fn directory(path: &Path) -> Option<bool> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.file_type().is_symlink() => None,
        Ok(metadata) => Some(metadata.is_dir()),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {
            Some(false)
        }
        Err(_) => None,
    }
}
