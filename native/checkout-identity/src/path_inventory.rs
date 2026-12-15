//! Owner: bounded directory name selection for pathlib inventories.
//! Allowed imports: std filesystem and serde. Forbidden imports: state readers, writes and policy.
//! Callers/tests: workflow query dispatch and workflow_query_process_tests.
//! Verification: single-level and recursive fixtures, ordering, exclusions and refusals.
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;

#[derive(Default, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Projection {
    #[default]
    Paths,
    RequestStems,
    RegularFiles,
    JsonFileCount,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Inventory {
    root: PathBuf,
    patterns: Vec<String>,
    exclude: Vec<String>,
    recursive: bool,
    #[serde(default)]
    projection: Projection,
}

impl Inventory {
    fn valid(&self) -> bool {
        self.root.is_absolute()
            && self.root.canonicalize().ok().as_deref() == Some(self.root.as_path())
            && (1..=16).contains(&self.patterns.len())
            && self.exclude.len() <= 64
            && self.patterns.iter().chain(&self.exclude).all(|s| {
                !matches!(s.as_str(), "" | "." | "..")
                    && s.len() <= 255
                    && !s.contains(['/', '\0', '?', '[', ']'])
                    && s.matches('*').count() <= 1
            })
    }

    fn matches(&self, name: &str) -> bool {
        self.patterns.iter().any(|pattern| {
            if let Some((prefix, suffix)) = pattern.split_once('*') {
                name.strip_prefix(prefix)
                    .is_some_and(|rest| rest.ends_with(suffix))
            } else {
                name == pattern.as_str()
            }
        })
    }

    fn files(&self, count_only: bool) -> Option<Value> {
        let pattern = if count_only { "*.json" } else { "*" };
        if self.recursive || self.patterns != [pattern] || !self.exclude.is_empty() {
            return None;
        }
        let mut names = Vec::new();
        let mut count = 0;
        let mut remaining = 512 * 1024usize;
        for (index, entry) in fs::read_dir(&self.root).ok()?.enumerate() {
            if index >= 32_768 {
                return None;
            }
            let entry = entry.ok()?;
            let name = entry.file_name().into_string().ok()?;
            if !self.matches(&name) {
                continue;
            }
            let kind = entry.file_type().ok()?;
            // is_file() follows links. Leave those decisions to the original reader.
            if kind.is_symlink() {
                return None;
            }
            if kind.is_file() {
                count += 1;
                if !count_only {
                    remaining = remaining.checked_sub(name.len() + 3)?;
                    names.push(name);
                }
            }
        }
        if count_only {
            return Some(json!({"count": count}));
        }
        names.sort_unstable();
        Some(json!({"count": count, "paths": names}))
    }

    fn collect(&self) -> Option<Vec<PathBuf>> {
        let mut pending = vec![(PathBuf::new(), 0)];
        let mut paths = Vec::new();
        let mut budget = 32_768usize;
        let mut remaining = 512 * 1024usize;
        while let Some((relative, depth)) = pending.pop() {
            let directory = self.root.join(&relative);
            if depth > 64 || !fs::symlink_metadata(&directory).ok()?.is_dir() {
                return None;
            }
            for entry in fs::read_dir(directory).ok()? {
                budget = budget.checked_sub(1)?;
                let entry = entry.ok()?;
                let name = entry.file_name().into_string().ok()?;
                if self.exclude.contains(&name) {
                    continue;
                }
                // pathlib includes matching directories and links, but never recurses into links.
                if self.recursive && entry.file_type().ok()?.is_dir() {
                    pending.push((relative.join(&name), depth + 1));
                }
                if self.matches(&name) {
                    let path = relative.join(name);
                    remaining = remaining.checked_sub(path.as_os_str().len() + 3)?;
                    paths.push(path);
                }
            }
        }
        Some(paths)
    }
}

pub(super) fn select(payload: Value) -> Option<Value> {
    let query: Inventory = serde_json::from_value(payload).ok()?;
    if !query.valid() || query.root.components().any(|part| part.as_os_str() == "..") {
        return None;
    }
    match query.projection {
        Projection::RegularFiles => query.files(false),
        Projection::JsonFileCount => query.files(true),
        Projection::Paths => {
            let mut paths = query.collect()?;
            // Compare components like sorted(Path...), not the joined strings.
            paths.sort_unstable();
            Some(json!({"count": paths.len(), "paths": paths}))
        }
        Projection::RequestStems => {
            if query.recursive
                || query.patterns.len() != 1
                || !matches!(
                    query.patterns[0].as_str(),
                    "subreq-*.json" | "delreq-*.json"
                )
            {
                return None;
            }
            let paths = query.collect()?;
            let mut stems = BTreeSet::new();
            for path in &paths {
                stems.insert(path.to_str()?.split_once('.')?.0);
            }
            Some(json!({"count": stems.len(), "stems": stems}))
        }
    }
}
