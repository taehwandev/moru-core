//! owner: read-only Node manifest script discovery for doctor.
//! allowed imports: bounded local reads, existing Python JSON parser and std.
//! forbidden imports: command execution, permission policy, writes and installers.
//! callers/tests: completion probe and doctor permission count parity.
//! verification: root and immediate children, script order and reference fallback.
use crate::{
    atomic_sibling::AtomicSibling,
    python_json::{InputDiagnostic, PythonJson, Value as Source},
};
use serde_json::{json, Value};
use std::{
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
        let mut groups = Vec::new();
        Self::scan(project, false, fs::read_dir(project).ok()?, |names| {
            groups.push(Value::Array(names.into_iter().map(Value::String).collect()));
        })?;
        let mut reply = json!({});
        reply["scripts"] = Value::Array(groups);
        Some(reply)
    }

    pub(super) fn script_groups(
        project: &Path,
        entries: Vec<fs::DirEntry>,
        accept: impl FnMut(Vec<String>),
    ) -> Option<()> {
        Self::scan(project, true, entries.into_iter().map(Ok), accept)
    }

    fn scan(
        project: &Path,
        count_only: bool,
        entries: impl Iterator<Item = std::io::Result<fs::DirEntry>>,
        mut accept: impl FnMut(Vec<String>),
    ) -> Option<()> {
        let mut remaining = MAX_TOTAL;
        if let Some(names) = Self::read(project, &mut remaining, count_only)? {
            accept(names);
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
                if let Some(names) = Self::read(&entry.path(), &mut remaining, count_only)? {
                    accept(names);
                }
            }
        }
        Some(())
    }

    fn read(parent: &Path, remaining: &mut u64, count_only: bool) -> Option<Option<Vec<String>>> {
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
        match object.get("scripts") {
            Some(Source::Object(scripts)) => {
                Some(Some(scripts.iter().map(|(name, _)| name.clone()).collect()))
            }
            // Python iterates legacy sequences when expanding permissions.
            // Never publish their values through the script-name probe.
            Some(Source::Array(names)) if count_only && names.len() <= MAX_ENTRIES => Some(Some(
                names
                    .iter()
                    .map(|v| Some(v.as_str()?.to_owned()))
                    .collect::<Option<Vec<_>>>()?,
            )),
            Some(Source::String(text)) if count_only && text.len() <= MAX_ENTRIES => {
                Some(Some(text.chars().map(|ch| ch.to_string()).collect()))
            }
            None => Some(Some(Vec::new())),
            _ => None,
        }
    }
}
