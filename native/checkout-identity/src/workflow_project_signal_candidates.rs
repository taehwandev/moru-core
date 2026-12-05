//! owner: bounded project-signal basename enumeration.
//! allowed imports: read-only directory metadata, std, serde_json.
//! forbidden imports: file contents, routing decisions, writes, authority.
//! callers/tests: workflow_doc_surface_rules.py via workflow query; web 3D routing fixtures.
//! verification: deterministic depth-first order, bounds, negative routing fixtures.

use serde_json::{json, Value};
use std::{fs, io::ErrorKind, path::Path};

const ENTRY_LIMIT: usize = 32_768;

pub(super) fn candidates(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    let depth = payload.get("max_depth")?.as_u64()?;
    let files = payload.get("max_files")?.as_u64()?;
    if !root.is_absolute() || depth > 8 || !(1..=128).contains(&files) {
        return None;
    }
    let patterns = strings(payload.get("patterns")?)?;
    let skip = strings(payload.get("skip_dirs")?)?;
    if patterns.is_empty() || patterns.iter().any(|pattern| !supported(pattern)) {
        return None;
    }
    let root = root.canonicalize().ok()?;
    let mut scan = CandidateScan {
        root: &root,
        patterns,
        skip,
        entries_left: ENTRY_LIMIT,
        max_files: files as usize,
        paths: Vec::new(),
    };
    scan.visit(&root, depth)?;
    Some(json!({"paths": scan.paths}))
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    let values = value.as_array()?;
    if values.len() > 128 {
        return None;
    }
    values.iter().map(Value::as_str).collect()
}

fn supported(pattern: &str) -> bool {
    let literal = pattern.strip_prefix('*').unwrap_or(pattern);
    !literal.is_empty()
        && literal
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

struct CandidateScan<'a> {
    root: &'a Path,
    patterns: Vec<&'a str>,
    skip: Vec<&'a str>,
    entries_left: usize,
    max_files: usize,
    paths: Vec<String>,
}

impl CandidateScan<'_> {
    fn visit(&mut self, directory: &Path, depth: u64) -> Option<()> {
        if directory.canonicalize().ok()? != directory {
            return None;
        }
        let mut files = Vec::new();
        let mut children = Vec::new();
        for entry in fs::read_dir(directory).ok()? {
            self.entries_left = self.entries_left.checked_sub(1)?;
            let entry = entry.ok()?;
            let kind = entry.file_type().ok()?;
            if kind.is_symlink() {
                // Python distinguishes links to directories from links to files.
                return None;
            }
            let name = entry.file_name().into_string().ok()?;
            if kind.is_dir() {
                if depth > 0
                    && !name.starts_with('.')
                    && !self.skip.contains(&name.as_str())
                    && !is_nested_repo(&entry.path())?
                {
                    children.push(name);
                }
            } else if self.matches(&name) {
                files.push(name);
            }
        }
        files.sort_unstable();
        for name in files {
            let path = directory.join(name);
            self.paths
                .push(path.strip_prefix(self.root).ok()?.to_str()?.into());
            if self.paths.len() == self.max_files {
                return Some(());
            }
        }
        children.sort_unstable();
        for child in children {
            self.visit(&directory.join(child), depth - 1)?;
            if self.paths.len() == self.max_files {
                break;
            }
        }
        Some(())
    }

    fn matches(&self, name: &str) -> bool {
        self.patterns
            .iter()
            .any(|pattern| match pattern.strip_prefix('*') {
                Some(suffix) => name.ends_with(suffix),
                None => name == *pattern,
            })
    }
}

fn is_nested_repo(directory: &Path) -> Option<bool> {
    match fs::symlink_metadata(directory.join(".git")) {
        Ok(_) => Some(true),
        Err(error) if error.kind() == ErrorKind::NotFound => Some(false),
        Err(_) => None,
    }
}
