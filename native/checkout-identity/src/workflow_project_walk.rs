//! owner: bounded read-only document tree enumeration and index fingerprints;
//! allowed imports: filesystem metadata, path utilities, JSON, and SHA-256;
//! forbidden imports: file writes, provider execution, and routing policy;
//! callers/tests: workflow query probe, project_tree and workflow_wikimap adapters;
//! verification: traversal, exclusions, and fingerprint fixtures.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs, io,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

const MAX_ENTRIES: usize = 32_768;
const MAX_DEPTH: usize = 64;
const MAX_RESULT_BYTES: usize = 512 * 1024;

struct ProjectWalk<'a> {
    root: &'a Path,
    pruned: HashSet<&'a str>,
    entries: usize,
}

impl<'a> ProjectWalk<'a> {
    fn from_payload(payload: &'a Value) -> Option<Self> {
        let root = Path::new(payload.get("root")?.as_str()?);
        if !root.is_absolute() || root.canonicalize().ok()? != root {
            return None;
        }
        let pruned = strings(payload.get("pruned")?)?.into_iter().collect();
        Some(Self {
            root,
            pruned,
            entries: 0,
        })
    }

    fn collect(mut self, mut accept: impl FnMut(PathBuf, &str) -> Option<()>) -> Option<()> {
        let mut pending = vec![(PathBuf::new(), 0)];
        while let Some((relative, depth)) = pending.pop() {
            if depth > MAX_DEPTH {
                return None;
            }
            let directory = self.root.join(&relative);
            if fs::symlink_metadata(&directory).ok()?.is_symlink() {
                return None;
            }
            let mut children = Vec::new();
            for entry in fs::read_dir(directory).ok()? {
                self.entries += 1;
                if self.entries > MAX_ENTRIES {
                    return None;
                }
                let entry = entry.ok()?;
                let name = entry.file_name();
                let name = name.to_str()?;
                let path = relative.join(name);
                let ty = entry.file_type().ok()?;
                if ty.is_dir() {
                    if !self.pruned.contains(name) && !self.pruned.contains(path.to_str()?) {
                        children.push((path, depth + 1));
                    }
                } else if !(name.starts_with("._")
                    || (ty.is_symlink() && fs::metadata(entry.path()).ok()?.is_dir()))
                {
                    accept(path, name)?;
                }
            }
            // os.walk yields files in the directory before walking its children.
            pending.extend(children.into_iter().rev());
        }
        Some(())
    }
}

fn strings(value: &Value) -> Option<Vec<&str>> {
    let items = value.as_array()?;
    if items.len() > 512 {
        return None;
    }
    items
        .iter()
        .map(|item| {
            item.as_str()
                .filter(|text| text.len() <= 1024 && !text.contains('\0'))
        })
        .collect()
}

pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "project-walk-paths" => paths(payload),
        "wikimap-index-signature" => index_signature(payload),
        "doc-graph-cache-key" => graph_key(payload),
        _ => None,
    }
}

fn paths(payload: &Value) -> Option<Value> {
    let name = payload.get("name")?.as_str()?;
    let suffix = name.strip_prefix('*').filter(|part| !part.is_empty());
    let mut paths = Vec::new();
    let mut budget = super::markdown_validation::response_budget::Budget::new(MAX_RESULT_BYTES);
    ProjectWalk::from_payload(payload)?.collect(|path, file| {
        if name.is_empty() || suffix.map_or(file == name, |suffix| file.ends_with(suffix)) {
            let relative = Value::String(path.into_os_string().into_string().ok()?);
            if !budget.accepts(&relative, 1) {
                return None;
            }
            paths.push(relative);
        }
        Some(())
    })?;
    let mut result = json!({});
    result["paths"] = Value::Array(paths);
    Some(result)
}

fn graph_key(payload: &Value) -> Option<Value> {
    let root = Path::new(payload.get("root")?.as_str()?);
    if !root.is_absolute() || root.canonicalize().ok()? != root {
        return None;
    }
    let builder = payload.get("builder")?.as_str()?;
    let paths = payload.get("paths")?.as_array()?;
    if !builder.is_ascii() || paths.len() > MAX_ENTRIES {
        return None;
    }
    let mut digest = Sha256::new();
    digest.update(builder);
    for item in paths {
        let name = item.as_str()?;
        if name.split('/').any(|part| matches!(part, "" | "." | "..")) {
            return None;
        }
        digest.update(name);
        let path = root.join(name);
        let stat = match fs::metadata(&path) {
            Ok(stat) => stat,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                digest.update(b"\0absent\0");
                continue;
            }
            Err(_) => return None,
        };
        let mtime = nanos(stat.mtime(), stat.mtime_nsec());
        let ctime = nanos(stat.ctime(), stat.ctime_nsec());
        digest.update(format!(
            "\0{}\0{}\0{}\0{mtime}\0{ctime}\0",
            stat.dev(),
            stat.ino(),
            stat.len()
        ));
        if fs::symlink_metadata(&path).ok()?.is_symlink() {
            let link = fs::read_link(path).ok()?;
            let link = link.to_str()?;
            if !link.is_empty() {
                digest.update(b"\0link\0");
                digest.update(link);
            }
        }
    }
    Some(json!({"key": format!("{:x}", digest.finalize())}))
}

fn index_signature(payload: &Value) -> Option<Value> {
    let walk = ProjectWalk::from_payload(payload)?;
    let root = walk.root;
    let pin = payload.get("pin")?.as_str()?;
    let ignores = strings(payload.get("ignores")?)?;
    let extensions = strings(payload.get("extensions")?)?;
    if !root.join(".wikimap/index.db").try_exists().ok()? {
        return Some(json!({"signature": ""}));
    }
    let mut digest = Sha256::new();
    digest.update(pin);
    for ignored in ignores {
        digest.update(format!("\0ignore:{ignored}"));
    }
    let control = root.join(".wikimapignore");
    if control.try_exists().ok()? {
        add_stamp(&mut digest, root, Path::new(".wikimapignore"))?;
    } else {
        digest.update(b"\0.wikimapignore:absent");
    }
    let mut candidates = Vec::new();
    walk.collect(|path, name| {
        if name != "MAP.md"
            && path
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(|ext| {
                    extensions.iter().any(|suffix| {
                        suffix
                            .strip_prefix('.')
                            .is_some_and(|value| ext.eq_ignore_ascii_case(value))
                    })
                })
        {
            candidates.push(path);
        }
        Some(())
    })?;
    candidates.sort_unstable();
    for relative in candidates {
        add_stamp(&mut digest, root, &relative)?;
    }
    Some(json!({"signature": format!("{:x}", digest.finalize())}))
}

fn add_stamp(digest: &mut Sha256, root: &Path, relative: &Path) -> Option<()> {
    let stat = fs::metadata(root.join(relative)).ok()?;
    let mtime = nanos(stat.mtime(), stat.mtime_nsec());
    digest.update(format!("\0{}:{}:{mtime}", relative.to_str()?, stat.len()));
    Some(())
}

fn nanos(seconds: i64, fraction: i64) -> i128 {
    i128::from(seconds) * 1_000_000_000 + i128::from(fraction)
}
