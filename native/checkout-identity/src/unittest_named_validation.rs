//! Owner: read-only validation of named selectors under flat Python source modules.
//! Allowed imports: std filesystem metadata, serde_json and shared verification selectors.
//! Forbidden: importing test modules, executing tests, writes or authority.
//! Callers/tests: unittest_command and test_verification_admission_native_callers.
//! Verification: selector syntax and unambiguous plain source. Package and unusual forms decline.
use crate::next_verification::VerificationSelectors;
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
    let max_suffix = source.iter().chain(&others).map(|s| s.len()).max()?;
    let mut checked = HashSet::new();
    for name in names {
        let name = name.as_str()?;
        if !VerificationSelectors::named_selector_shape(directory, name, max_suffix)? {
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

#[test]
fn named_unicode_selectors_still_require_one_plain_source() {
    let dir = std::env::temp_dir().join(format!("moru-named-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let dir = dir.canonicalize().unwrap();
    fs::write(dir.join("test_검증.py"), "raise RuntimeError()").unwrap();
    let check = |name: &str| {
        validate(&json!({
            "directory": dir, "selectors": [name],
            "source_suffixes": [".py"], "other_suffixes": [".pyc"]
        }))
    };
    let long = format!(
        "test_검증.{}.{}.{}.{}",
        "한".repeat(58),
        "한".repeat(57),
        "한".repeat(57),
        "한".repeat(57)
    );
    assert_eq!(long.chars().count(), 240);
    assert_eq!(check(&long), Some(json!({"valid":true})));
    assert!(check(&format!("{long}가")).is_none());
    let name = "test_검증.사례.test_한글2";
    assert_eq!(check(name), Some(json!({"valid":true})));
    assert_eq!(check("test_검증.é"), Some(json!({"valid":true})));
    for invalid in ["test_검증.1사례", "test_검증.\u{301}a", "test_검증..한글"] {
        assert!(check(invalid).is_none());
    }
    fs::write(dir.join("test_검증.pyc"), "").unwrap();
    assert!(check(name).is_none());
    fs::remove_dir_all(dir).unwrap();
}
