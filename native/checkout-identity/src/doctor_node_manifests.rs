//! owner: read-only Node manifest script discovery for doctor.
//! allowed imports: bounded local reads, existing Python JSON parser and std.
//! forbidden imports: command execution, permission policy, writes and installers.
//! callers/tests: completion probe and doctor permission count parity.
//! verification: root and immediate children, script order and reference fallback.
use crate::{
    atomic_sibling::AtomicSibling,
    python_json::{InputDiagnostic, Object, PythonJson, Value as Source},
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    io::{ErrorKind, Read},
    path::Path,
};

pub(super) struct DoctorNodeManifests;

const MAX_ENTRIES: usize = 4096;
const MAX_MANIFEST: u64 = 256 * 1024;
const MAX_TOTAL: u64 = 1024 * 1024;
const EXCLUDED_NAMES: [&str; 5] = ["node_modules", ".git", "dist", ".next", "build"];

impl DoctorNodeManifests {
    pub(super) fn inspect(payload: &Value) -> Option<Value> {
        let project = super::doctor_project::DoctorProject::project(payload)?;
        let mut reply = json!({});
        reply["scripts"] = Self::script_groups(project, fs::read_dir(project).ok()?)?;
        Some(reply)
    }

    pub(super) fn preview_scripts(project: &Path, entries: Vec<fs::DirEntry>) -> Option<Value> {
        let groups = Self::script_groups(project, entries.into_iter().map(Ok))?;
        let rows = groups.as_array()?;
        let mut remaining_names = MAX_ENTRIES;
        let mut remaining_bytes = MAX_MANIFEST;
        if rows.len() > MAX_ENTRIES {
            return None;
        }
        for group in rows {
            let names = group.as_array()?;
            remaining_names = remaining_names.checked_sub(names.len())?;
            for name in names {
                remaining_bytes = remaining_bytes.checked_sub(name.as_str()?.len() as u64)?;
            }
        }
        Some(groups)
    }

    fn script_groups(
        project: &Path,
        entries: impl Iterator<Item = std::io::Result<fs::DirEntry>>,
    ) -> Option<Value> {
        let mut groups = Vec::new();
        Self::scan(project, entries, |scripts| {
            let names = match scripts {
                Some(Source::Object(map)) => map
                    .iter()
                    .map(|(key, _)| Value::String(key.clone()))
                    .collect(),
                None => Vec::new(),
                _ => return None,
            };
            groups.push(Value::Array(names));
            Some(())
        })?;
        Some(Value::Array(groups))
    }

    pub(super) fn unique_scripts(
        project: &Path,
        entries: Vec<fs::DirEntry>,
    ) -> Option<Option<HashSet<String>>> {
        // Absence and an empty manifest have different installation permissions.
        let mut names = None;
        Self::scan(project, entries.into_iter().map(Ok), |scripts| {
            Self::collect_names(scripts, names.get_or_insert_with(HashSet::new))
        })?;
        Some(names)
    }

    fn collect_names(scripts: Option<&Source>, names: &mut HashSet<String>) -> Option<()> {
        let mut insert = |name: &str| {
            if !names.contains(name) {
                names.insert(name.to_owned());
            }
        };
        match scripts {
            Some(Source::Object(map)) => {
                for (key, _) in map.iter() {
                    insert(key);
                }
            }
            // Legacy sequences are accepted for counts only.
            Some(Source::Array(items)) if items.len() <= MAX_ENTRIES => {
                for item in items {
                    insert(item.as_str()?);
                }
            }
            Some(Source::String(text)) if text.len() <= MAX_ENTRIES => {
                let mut buffer = [0; 4];
                for ch in text.chars() {
                    insert(ch.encode_utf8(&mut buffer));
                }
            }
            None => {}
            _ => return None,
        }
        Some(())
    }

    fn scan(
        project: &Path,
        entries: impl Iterator<Item = std::io::Result<fs::DirEntry>>,
        mut accept: impl FnMut(Option<&Source>) -> Option<()>,
    ) -> Option<()> {
        let mut remaining = MAX_TOTAL;
        if let Some(names) = Self::read(project, &mut remaining)? {
            accept(names.get("scripts"))?;
        }
        for (index, entry) in entries.enumerate() {
            if index == MAX_ENTRIES {
                return None;
            }
            let entry = entry.ok()?;
            let entry_name = entry.file_name();
            if EXCLUDED_NAMES.iter().any(|name| entry_name == *name) {
                continue;
            }
            let kind = entry.file_type().ok()?;
            if kind.is_symlink() && entry.path().is_dir() {
                return None;
            }
            if kind.is_dir() {
                if let Some(names) = Self::read(&entry.path(), &mut remaining)? {
                    accept(names.get("scripts"))?;
                }
            }
        }
        Some(())
    }

    fn read(parent: &Path, remaining: &mut u64) -> Option<Option<Object>> {
        match fs::symlink_metadata(parent.join("package.json")) {
            Ok(metadata) if metadata.is_dir() => return Some(None),
            Ok(metadata) if metadata.is_file() => {}
            Err(error) if error.kind() == ErrorKind::NotFound => return Some(None),
            _ => return None,
        }
        let directory = AtomicSibling::open_directory(parent)?;
        let manifest = AtomicSibling::open_relative(&directory, c"package.json", libc::O_RDONLY)?;
        let metadata = manifest.metadata().ok()?;
        let limit = (*remaining).min(MAX_MANIFEST);
        if !metadata.is_file() || metadata.len() > limit {
            return None;
        }
        let mut bytes = Vec::new();
        manifest.take(limit + 1).read_to_end(&mut bytes).ok()?;
        if bytes.len() as u64 > limit {
            return None;
        }
        *remaining -= bytes.len() as u64;
        let Ok(text) = std::str::from_utf8(&bytes) else {
            return Some(None);
        };
        // JSON accepts CR and LF between tokens and rejects either inside a
        // string. Syntax errors are skipped without exposing line positions.
        // Apply the portable limit to JSON integers only. Script bodies and
        // metadata often contain long digit strings that need no conversion.
        let object = match PythonJson::parse_with_diagnostic(text, Some(640), None) {
            Ok(Some(Source::Object(object))) => object,
            Err(InputDiagnostic::Syntax(_)) => return Some(None),
            _ => return None,
        };
        Some(Some(object))
    }
}

#[test]
fn count_deduplicates_across_shapes_and_declines_invalid_sequences() {
    let mut names = HashSet::new();
    for text in [r#"{"test":null}"#, r#"["test","한","한"]"#, r#""한한🙂""#] {
        let value = PythonJson::parse(text).unwrap();
        DoctorNodeManifests::collect_names(Some(&value), &mut names).unwrap();
    }
    assert_eq!(
        names,
        HashSet::from(["test".to_owned(), "한".to_owned(), "🙂".to_owned()])
    );
    for text in ["null", "[false]"] {
        let value = PythonJson::parse(text).unwrap();
        assert!(DoctorNodeManifests::collect_names(Some(&value), &mut names).is_none());
    }
}
