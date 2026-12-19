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

const BUILD_DIRS: [&str; 3] = ["dist", "build", "out"];

#[derive(Debug, PartialEq)]
enum Build {
    Directory(&'static str),
    SourceOnly,
}

fn choose_build(request: &str, mut present: impl FnMut(&str) -> Option<bool>) -> Option<Build> {
    for name in BUILD_DIRS {
        if (request == "auto" || request == name) && present(name)? {
            return Some(Build::Directory(name));
        }
    }
    if request == "auto" && !present("")? {
        return Some(Build::SourceOnly);
    }
    None
}

// An uncertain earlier candidate must defer to Python rather than silently
// selecting a later build. Never walk the project root as a build directory.
fn has_page(directory: &Path) -> Option<bool> {
    for (path, is_root) in [
        (directory.to_owned(), true),
        (directory.join("index.html"), false),
    ] {
        match fs::symlink_metadata(path) {
            Ok(meta) if meta.file_type().is_symlink() => return None,
            Ok(meta) if is_root && !meta.is_dir() => return Some(false),
            Ok(meta) if !is_root => return Some(meta.is_file()),
            Ok(_) => {}
            Err(err) if err.kind() == ErrorKind::NotFound => return Some(false),
            Err(_) => return None,
        }
    }
    None
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let input = payload.as_object()?;
    if input.len() != 2 {
        return None;
    }
    let project = Path::new(input.get("project")?.as_str()?);
    let build_root = input.get("build_root")?.as_str()?;
    if !project.is_absolute() || (build_root != "auto" && !BUILD_DIRS.contains(&build_root)) {
        return None;
    }
    let project = project.canonicalize().ok()?;
    let dist = match choose_build(build_root, |name| has_page(&project.join(name)))? {
        Build::Directory(name) => Some(project.join(name)),
        Build::SourceOnly => None,
    };

    let mut digest = Sha256::new();
    let mut entries_left = ENTRY_LIMIT;
    let mut bytes_left = TOTAL_LIMIT;
    let mut bytes = Vec::new();
    for root in dist.into_iter().chain(std::iter::once(project.join("src"))) {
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

#[test]
fn build_precedence_keeps_explicit_roots_and_declines_uncertain_candidates() {
    assert_eq!(
        choose_build("auto", |_| Some(true)),
        Some(Build::Directory("dist"))
    );
    assert_eq!(
        choose_build("auto", |name| Some(name != "dist")),
        Some(Build::Directory("build"))
    );
    assert_eq!(
        choose_build("auto", |name| Some(name == "out")),
        Some(Build::Directory("out"))
    );
    assert_eq!(
        choose_build("out", |_| Some(true)),
        Some(Build::Directory("out"))
    );
    assert_eq!(choose_build("out", |_| Some(false)), None);
    assert_eq!(
        choose_build("auto", |_| Some(false)),
        Some(Build::SourceOnly)
    );
    assert_eq!(choose_build("auto", |name| Some(name.is_empty())), None);
    assert_eq!(
        choose_build("auto", |name| (!name.is_empty()).then_some(false)),
        None
    );
    assert_eq!(
        choose_build("auto", |name| (name != "dist").then_some(true)),
        None
    );
    for name in [".", "../dist", "src", "/tmp"] {
        assert_eq!(
            choose_build(name, |_| panic!("invalid root reached filesystem")),
            None
        );
    }
}
