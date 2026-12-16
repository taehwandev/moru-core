//! owner: per-path SHA-256 tree-hash attestation and incremental scope verification.
//! allowed imports: std filesystem/paths/collections, PythonText, serde JSON and SHA-256.
//! forbidden imports: git writes, network, providers and publication authority.
//! callers/tests: completion probe (`incremental-scope-hashes`, `incremental-scope-verify`) and unit tests.
//! verification: containment, deleted sentinel, 1-byte mutation rejection and out-of-scope dirty partitioning.
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    fs::{self, File},
    io::{ErrorKind, Read},
    path::{Component, Path, PathBuf},
};

const DELETED_SENTINEL: &str = "<deleted>";
const EMPTY_SCOPE_SENTINEL: &str = "<empty-scope>";
const MAX_SYMLINK_HOPS: usize = 40;

pub(super) struct IncrementalFinishScope;

impl IncrementalFinishScope {
    pub(super) fn hashes(payload: &Value) -> Option<Value> {
        let project = payload.get("project")?.as_str()?;
        if project.is_empty() {
            return None;
        }
        let items = payload.get("paths")?.as_array()?;
        let paths = items
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?;
        let root = Self::resolve_like_python(Path::new(project))?;
        let computed = Self::compute_hashes(&root, &paths)?;
        let mut map = Map::with_capacity(computed.len());
        for (path, digest) in computed {
            map.insert(path, Value::String(digest));
        }
        Some(json!({"hashes": map}))
    }

    pub(super) fn verify(payload: &Value) -> Option<Value> {
        let project = payload.get("project")?.as_str()?;
        if project.is_empty() {
            return None;
        }
        let attested_obj = payload.get("attested_hashes")?.as_object()?;
        if attested_obj.is_empty() {
            return Some(json!({
                "valid": false,
                "changed_paths": [EMPTY_SCOPE_SENTINEL],
                "out_of_scope_dirty": [],
            }));
        }
        let mut attested = BTreeMap::new();
        for (key, value) in attested_obj {
            attested.insert(key.clone(), value.as_str()?.to_owned());
        }
        let dirty: Vec<&str> = match payload.get("current_dirty_paths") {
            None | Some(Value::Null) => Vec::new(),
            Some(Value::Array(items)) => items
                .iter()
                .map(Value::as_str)
                .collect::<Option<Vec<_>>>()?,
            Some(_) => return None,
        };
        let root = Self::resolve_like_python(Path::new(project))?;
        let keys: Vec<&str> = attested.keys().map(String::as_str).collect();
        let current = Self::compute_hashes(&root, &keys)?;
        let changed: Vec<String> = attested
            .iter()
            .filter(|(rel, expected)| current.get(rel.as_str()) != Some(*expected))
            .map(|(rel, _)| rel.clone())
            .collect();
        let mut out_of_scope = BTreeSet::new();
        for raw in dirty {
            let trimmed = raw.trim_matches(PythonText::whitespace);
            if !trimmed.is_empty() && !attested.contains_key(trimmed) {
                out_of_scope.insert(trimmed.to_owned());
            }
        }
        Some(json!({
            "valid": changed.is_empty(),
            "changed_paths": changed,
            "out_of_scope_dirty": out_of_scope.into_iter().collect::<Vec<_>>(),
        }))
    }

    fn compute_hashes(root: &Path, paths: &[&str]) -> Option<BTreeMap<String, String>> {
        let mut unique = BTreeSet::new();
        for raw in paths {
            let trimmed = raw.trim_matches(PythonText::whitespace);
            if !trimmed.is_empty() {
                unique.insert(trimmed);
            }
        }
        let mut hashes = BTreeMap::new();
        for raw in unique {
            let target = Self::resolve_like_python(&root.join(raw))?;
            if !target.starts_with(root) {
                continue;
            }
            hashes.insert(raw.to_owned(), Self::file_sha256(&target)?);
        }
        Some(hashes)
    }

    pub(super) fn resolve_like_python(path: &Path) -> Option<PathBuf> {
        let absolute = if path.is_absolute() {
            path.to_owned()
        } else {
            std::env::current_dir().ok()?.join(path)
        };
        let mut parts: VecDeque<_> = absolute
            .components()
            .map(|part| part.as_os_str().to_owned())
            .collect();
        let mut resolved = PathBuf::new();
        let mut links = 0usize;
        while let Some(part) = parts.pop_front() {
            match Path::new(&part).components().next()? {
                Component::RootDir => resolved = PathBuf::from("/"),
                Component::CurDir => {}
                Component::ParentDir => {
                    resolved.pop();
                }
                Component::Normal(name) => {
                    let next = resolved.join(name);
                    match fs::symlink_metadata(&next) {
                        Ok(metadata) if metadata.file_type().is_symlink() => {
                            links += 1;
                            if links > MAX_SYMLINK_HOPS {
                                return None;
                            }
                            let target = fs::read_link(&next).ok()?;
                            for component in target.components().rev() {
                                parts.push_front(component.as_os_str().to_owned());
                            }
                        }
                        Ok(_) => resolved = next,
                        Err(error) if error.kind() == ErrorKind::NotFound => resolved = next,
                        Err(_) => return None,
                    }
                }
                _ => return None,
            }
        }
        Some(resolved)
    }

    fn file_sha256(path: &Path) -> Option<String> {
        match fs::metadata(path) {
            Err(error) if error.kind() == ErrorKind::NotFound => {
                return Some(DELETED_SENTINEL.to_owned());
            }
            Err(_) => return None,
            Ok(metadata) if metadata.is_dir() => return Some(DELETED_SENTINEL.to_owned()),
            Ok(metadata) if !metadata.is_file() => return None,
            Ok(_) => {}
        }
        let mut file = File::open(path).ok()?;
        let mut digest = Sha256::new();
        let mut buffer = [0u8; 65536];
        loop {
            let count = file.read(&mut buffer).ok()?;
            if count == 0 {
                break;
            }
            digest.update(&buffer[..count]);
        }
        Some(format!("{:x}", digest.finalize()))
    }
}

#[cfg(test)]
mod tests {
    use super::IncrementalFinishScope;
    use serde_json::json;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn scratch_dir(label: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-inc-scope-{label}-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn hashes_and_verifies_scope_with_out_of_scope_dirty_and_negative_controls() {
        let root = scratch_dir("verify");
        let outside = scratch_dir("outside");
        fs::write(root.join("a.py"), "x = 1\n").unwrap();
        fs::write(root.join("b.py"), "y = 2\n").unwrap();
        fs::write(root.join("unrelated.log"), "noise\n").unwrap();
        fs::write(outside.join("secret.txt"), "nope\n").unwrap();

        let hashed = IncrementalFinishScope::hashes(&json!({
            "project": root.to_str().unwrap(),
            "paths": ["b.py", " a.py ", "a.py", "../escape.txt", outside.join("secret.txt").to_str().unwrap()],
        }))
        .unwrap();
        let hashes = hashed["hashes"].as_object().unwrap();
        assert_eq!(hashes.len(), 2);
        assert!(hashes.contains_key("a.py"));
        assert!(hashes.contains_key("b.py"));

        fs::write(root.join("unrelated.log"), "more noise\n").unwrap();
        let ok = IncrementalFinishScope::verify(&json!({
            "project": root.to_str().unwrap(),
            "attested_hashes": hashes,
            "current_dirty_paths": ["a.py", "unrelated.log", " unrelated.log "],
        }))
        .unwrap();
        assert_eq!(ok["valid"], true);
        assert_eq!(ok["changed_paths"], json!([]));
        assert_eq!(ok["out_of_scope_dirty"], json!(["unrelated.log"]));

        fs::write(root.join("a.py"), "x = 2\n").unwrap();
        let mutated = IncrementalFinishScope::verify(&json!({
            "project": root.to_str().unwrap(),
            "attested_hashes": hashes,
            "current_dirty_paths": null,
        }))
        .unwrap();
        assert_eq!(mutated["valid"], false);
        assert_eq!(mutated["changed_paths"], json!(["a.py"]));

        fs::write(root.join("a.py"), "x = 1\n").unwrap();
        fs::remove_file(root.join("b.py")).unwrap();
        let deleted = IncrementalFinishScope::verify(&json!({
            "project": root.to_str().unwrap(),
            "attested_hashes": hashes,
        }))
        .unwrap();
        assert_eq!(deleted["valid"], false);
        assert_eq!(deleted["changed_paths"], json!(["b.py"]));

        let empty = IncrementalFinishScope::verify(&json!({
            "project": root.to_str().unwrap(),
            "attested_hashes": {},
        }))
        .unwrap();
        assert_eq!(empty["valid"], false);
        assert_eq!(empty["changed_paths"], json!(["<empty-scope>"]));

        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_dir_all(&outside);
    }
}
