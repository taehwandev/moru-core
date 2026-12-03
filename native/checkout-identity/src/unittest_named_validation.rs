//! Owner: read-only validation of named selectors under flat Python source modules.
//! Allowed imports: std filesystem metadata and serde_json.
//! Forbidden: importing test modules, executing tests, writes or authority.
//! Callers/tests: unittest_command and test_verification_admission_native_callers.
//! Verification: selector syntax and unambiguous plain source. Package and unusual forms decline.
use serde_json::{json, Value};
use std::{collections::HashSet, fs, io::ErrorKind, path::Path};

pub(crate) fn validate(payload: &Value) -> Option<Value> {
    let directory = Path::new(payload.get("directory")?.as_str()?);
    let names = payload.get("selectors")?.as_array()?;
    let source = suffixes(payload.get("source_suffixes")?)?;
    let others = suffixes(payload.get("other_suffixes")?)?;
    if !directory.is_absolute()
        || directory.canonicalize().ok()? != directory
        || !directory.is_dir()
        || !(1..=64).contains(&names.len())
        || source.is_empty()
    {
        return None;
    }
    let mut checked = HashSet::new();
    for name in names {
        let name = name.as_str()?;
        if name.len() > 240 || !name.split('.').all(identifier) {
            return None;
        }
        let module = name.split('.').next()?;
        if checked.insert(module) {
            flat_source(directory, module, &source, &others)?;
        }
    }
    Some(json!({"valid": true}))
}

fn flat_source(directory: &Path, module: &str, source: &[&str], others: &[&str]) -> Option<()> {
    // If the module stem is absent, no deeper selector prefix can be
    // a competing module, package, initializer, bytecode or extension.
    if !absent(&directory.join(module))? {
        return None;
    }
    let mut sources = 0;
    for suffix in source {
        let path = directory.join(format!("{module}{suffix}"));
        match fs::symlink_metadata(path) {
            Ok(metadata) if metadata.is_file() => sources += 1,
            Err(error) if error.kind() == ErrorKind::NotFound => continue,
            _ => return None,
        }
    }
    if sources != 1 {
        return None;
    }
    for suffix in others {
        if !absent(&directory.join(format!("{module}{suffix}")))? {
            return None;
        }
    }
    Some(())
}

fn suffixes(value: &Value) -> Option<Vec<&str>> {
    let values = value.as_array()?;
    if values.len() > 32 {
        return None;
    }
    values
        .iter()
        .map(|value| {
            let suffix = value.as_str()?;
            (suffix.starts_with('.')
                && suffix.len() <= 128
                && suffix
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(&byte)))
            .then_some(suffix)
        })
        .collect()
}

fn absent(path: &Path) -> Option<bool> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == ErrorKind::NotFound => Some(true),
        Err(_) => None,
        Ok(_) => Some(false),
    }
}

fn identifier(part: &str) -> bool {
    let mut bytes = part.bytes();
    bytes
        .next()
        .is_some_and(|byte| byte == b'_' || byte.is_ascii_alphabetic())
        && bytes.all(|byte| byte == b'_' || byte.is_ascii_alphanumeric())
}
