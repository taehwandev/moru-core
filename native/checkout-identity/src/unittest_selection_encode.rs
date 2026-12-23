//! owner: full bounded named unittest selector validation and canonical encoding (flat and package trees).
//! allowed imports: serde_json, VerificationSelectors, PythonText and read-only standard filesystem/path checks.
//! forbidden imports: importing Python modules, executing tests, writes, and authority grants.
//! callers/tests: agent_unittest_selection, agent_verification_hook, test_agent_unittest_selection.
//! verification: exact directory casing, symlink containment, module/package ambiguity, and deduplicated encoding.

use crate::{next_verification::VerificationSelectors, python_text::PythonText};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    ffi::OsStr,
    fs,
    path::{Path, PathBuf},
};

const PREFIX: &str = "@selectors:";

pub(super) fn encode(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let directory = Path::new(obj.get("directory")?.as_str()?);
    let source_suffixes = suffixes(obj.get("source_suffixes")?)?;
    let other_suffixes = suffixes(obj.get("other_suffixes")?)?;
    if source_suffixes.is_empty() {
        return None;
    }
    let Some(names_arr) = obj.get("names").and_then(Value::as_array) else {
        return Some(json!({"error": "select 1 to 64 named tests"}));
    };
    if names_arr.is_empty() || names_arr.len() > 64 {
        return Some(json!({"error": "select 1 to 64 named tests"}));
    }
    let root = fs::canonicalize(directory).ok()?;
    let max_suffix = source_suffixes
        .iter()
        .chain(&other_suffixes)
        .map(|s| s.len())
        .max()?;
    // Validate and resolve each name before inspecting the next, as Python
    // reports the first failure in input order. Share only prefix metadata.
    let mut checked = HashMap::new();
    let mut names = Vec::with_capacity(names_arr.len());
    for item in names_arr {
        let Some(name) = item.as_str() else {
            return Some(json!({"error": "test selectors must be dotted Python identifiers"}));
        };
        if !VerificationSelectors::named_selector_shape(directory, name, max_suffix)? {
            return Some(json!({"error": "test selectors must be dotted Python identifiers"}));
        }
        names.push(name);
        let mut start = 0;
        let mut found = false;
        let mut candidate = directory.to_path_buf();
        for part in name.split('.') {
            let end = start + part.len();
            candidate.push(part);
            start = end + 1;
            let result = checked.entry(&name[..end]).or_insert_with(|| {
                check_prefix(&root, &candidate, &source_suffixes, &other_suffixes)
            });
            match *result {
                Ok(hit) => found |= hit,
                Err(msg) => return Some(json!({"error": msg})),
            }
        }
        if !found {
            return Some(
                json!({"error": "test selector must resolve inside the selected test directory"}),
            );
        }
    }

    let mut seen = HashSet::new();
    let deduped: Vec<&str> = names.into_iter().filter(|n| seen.insert(*n)).collect();
    let compact = serde_json::to_string(&deduped).ok()?;
    let encoded = format!("{PREFIX}{}", PythonText::escape_json_unicode(&compact));
    Some(json!({"encoded": encoded}))
}

fn check_prefix(
    root: &Path,
    candidate: &Path,
    source_suffixes: &[&str],
    other_suffixes: &[&str],
) -> Result<bool, &'static str> {
    let exists = present(candidate);
    if exists && candidate.is_dir() && !exact_dir_casing(candidate) {
        return Err("named test selectors require exact filesystem casing");
    }
    if exists && !fs::canonicalize(candidate).is_ok_and(|resolved| resolved.starts_with(root)) {
        return Err("test selector directory escapes its test directory");
    }

    let candidate_str = candidate
        .to_str()
        .ok_or("test source or initializer escapes its test directory or is unavailable")?;
    let sources: Vec<PathBuf> = source_suffixes
        .iter()
        .map(|s| PathBuf::from(format!("{candidate_str}{s}")))
        .collect();
    let initializers: Vec<PathBuf> = source_suffixes
        .iter()
        .map(|s| candidate.join(format!("__init__{s}")))
        .collect();

    for path in sources.iter().chain(initializers.iter()) {
        if present(path)
            && (!fs::canonicalize(path).is_ok_and(|resolved| resolved.starts_with(root))
                || !path.is_file())
        {
            return Err("test source or initializer escapes its test directory or is unavailable");
        }
    }

    let modules = sources.iter().filter(|p| present(p)).count();
    let packages = initializers.iter().filter(|p| present(p)).count();
    if (modules > 0 && exists && candidate.is_dir()) || modules > 1 || packages > 1 {
        return Err("test selector has ambiguous module and package sources");
    }
    for suffix in other_suffixes {
        let mod_other = PathBuf::from(format!("{candidate_str}{suffix}"));
        let init_other = candidate.join(format!("__init__{suffix}"));
        if present(&mod_other) || present(&init_other) {
            return Err("named test selection requires unambiguous Python source");
        }
    }
    Ok(modules > 0 || packages > 0)
}

fn present(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

fn exact_dir_casing(candidate: &Path) -> bool {
    let Some(name) = candidate.file_name() else {
        return false;
    };
    let Some(parent) = candidate.parent() else {
        return false;
    };
    let Ok(entries) = fs::read_dir(parent) else {
        return false;
    };
    entries
        .filter_map(Result::ok)
        .any(|entry| entry.file_name() == OsStr::new(name))
}

fn suffixes(value: &Value) -> Option<Vec<&str>> {
    let values = value.as_array()?;
    if values.len() > 32 {
        return None;
    }
    values
        .iter()
        .map(|item| {
            let s = item.as_str()?;
            (s.starts_with('.')
                && s.len() <= 128
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)))
            .then_some(s)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_package_selectors_and_rejects_bad_casing_and_ambiguity() {
        let dir = std::env::temp_dir().join(format!("moru-utsel-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let pkg = dir.join("ns");
        fs::create_dir_all(&pkg).unwrap();
        fs::write(pkg.join("test_case.py"), "pass\n").unwrap();
        let req = |names: Value| {
            encode(&json!({
                "directory": dir.to_string_lossy(),
                "names": names,
                "source_suffixes": [".py"],
                "other_suffixes": [".pyc", ".so"]
            }))
            .unwrap()
        };
        assert_eq!(
            req(json!(["ns.test_case", "ns.test_case"])),
            json!({"encoded": "@selectors:[\"ns.test_case\"]"})
        );
        assert!(req(json!(["ns.test_case.A.one", "ns.test_case.A.two"]))["encoded"].is_string());
        let long = format!(
            "ns.test_case.{}.{}.{}.{}",
            "한".repeat(56),
            "한".repeat(56),
            "한".repeat(56),
            "한".repeat(56)
        );
        assert_eq!(long.chars().count(), 240);
        let encoded = req(json!([long, "ns.test_case", long]));
        let text = encoded["encoded"].as_str().unwrap();
        assert!(text.is_ascii());
        assert_eq!(
            serde_json::from_str::<Value>(text.strip_prefix(PREFIX).unwrap()).unwrap(),
            json!([long, "ns.test_case"])
        );
        let too_long = format!("{long}가");
        assert_eq!(
            req(json!([too_long]))["error"],
            "test selectors must be dotted Python identifiers"
        );
        assert_eq!(
            req(json!(["missing", too_long]))["error"],
            "test selector must resolve inside the selected test directory"
        );
        let name = "ns.test_case.사례.test_한글";
        assert_eq!(
            req(json!([name, "ns.test_case", name]))["encoded"],
            r#"@selectors:["ns.test_case.\uc0ac\ub840.test_\ud55c\uae00","ns.test_case"]"#
        );
        assert!(req(json!(["ns.test_case.2한글"]))["error"].is_string());
        assert_eq!(
            req(json!(["ns.test_case.é", "ns.test_case.e\u{301}"]))["encoded"],
            r#"@selectors:["ns.test_case.\u00e9","ns.test_case.e\u0301"]"#
        );
        for uncertain in ["ns.test_case.\u{301}e".to_owned(), "한".repeat(81)] {
            assert!(encode(&json!({
                "directory": dir, "names": [uncertain],
                "source_suffixes": [".py"], "other_suffixes": [".pyc"]
            }))
            .is_none());
        }
        assert!(req(json!(["ns.test_case.A.one", "ns.absent"]))["error"].is_string());
        assert!(req(json!(["NS.test_case"]))["error"].is_string());
        fs::write(pkg.join("__init__.pyc"), "x").unwrap();
        assert!(req(json!([name]))["error"].is_string());
        assert_eq!(
            req(json!(["ns.test_case"]))["error"],
            "named test selection requires unambiguous Python source"
        );
        let _ = fs::remove_dir_all(&dir);
    }
}
