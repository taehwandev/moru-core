//! owner: bounded file record hashing and symlink rule traversal for review reuse.
//! allowed imports: std filesystem/path/collections/time, sha1/sha2 and JSON.
//! forbidden imports: filesystem writes, Git execution, approval policy and network.
//! callers/tests: review_reuse_snapshot and review reuse parity fixtures.
//! verification: ctime-safe memo hits, 10k/256MB bounds and nested-link refusal.
use serde_json::{json, Map, Value};
use sha1::Sha1;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    fs,
    io::ErrorKind,
    os::unix::fs::MetadataExt,
    path::{Component, Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_FILES: usize = 10_000;
const MAX_BYTES: u64 = 256 * 1024 * 1024;
const RACY_WINDOW_NS: i128 = 2_000_000_000;

type MemoKey = (String, u64, u64, u32, u64, i128, i128);
type FileErr = (Option<i32>, &'static str);

pub(super) struct ReviewReuseFiles {
    memo: Option<HashMap<MemoKey, Value>>,
}

impl ReviewReuseFiles {
    pub(super) fn new(memo_path: Option<&str>) -> Self {
        Self { memo: memo_path.map(Self::load_memo) }
    }

    pub(super) fn records(
        &mut self,
        root: &Path,
        paths: &[String],
        follow_rules: bool,
    ) -> Result<Map<String, Value>, FileErr> {
        if paths.len() > MAX_FILES {
            return Err((None, "ValueError"));
        }
        let memo = &mut self.memo;
        let mut records = Map::new();
        let mut count = 0usize;
        let mut bytes = 0u64;
        let mut verified_parents: HashSet<PathBuf> = HashSet::new();
        let unique: BTreeSet<&str> = paths.iter().map(String::as_str).collect();
        for relative in unique {
            count += 1;
            if count > MAX_FILES {
                return Err((None, "ValueError"));
            }
            let rel = Path::new(relative);
            if rel.is_absolute() || rel.components().any(|c| matches!(c, Component::ParentDir)) {
                return Err((None, "ValueError"));
            }
            let path = root.join(rel);
            let parent = path.parent().ok_or((None, "ValueError"))?.to_path_buf();
            if !verified_parents.contains(&parent) {
                let canon = parent.canonicalize().map_err(Self::fs_err)?;
                if !canon.starts_with(root) || Self::symlinked_parent(root, &path) {
                    return Err((None, "ValueError"));
                }
                verified_parents.insert(parent);
            }
            let info = match fs::symlink_metadata(&path) {
                Ok(meta) => meta,
                Err(err) if err.kind() == ErrorKind::NotFound => {
                    records.insert(relative.into(), Value::Null);
                    continue;
                }
                Err(err) => return Err(Self::fs_err(err)),
            };
            if !(follow_rules && info.file_type().is_symlink()) {
                let rec = Self::regular(&path, &info, &mut bytes, memo.as_mut())?;
                records.insert(relative.into(), rec);
                continue;
            }
            let rec = Self::symlink_record(root, &path, &info, &mut count, &mut bytes, memo.as_mut())?;
            records.insert(relative.into(), rec);
        }
        Ok(records)
    }

    fn symlink_record(
        root: &Path, path: &Path, info: &fs::Metadata, count: &mut usize, bytes: &mut u64,
        mut memo: Option<&mut HashMap<MemoKey, Value>>,
    ) -> Result<Value, FileErr> {
        let target = path.canonicalize().map_err(Self::fs_err)?;
        let target_rel = target.strip_prefix(root).map_err(|_| (None, "ValueError"))?
            .to_str().ok_or((None, "ValueError"))?.to_owned();
        let mut contents = Map::new();
        let mut pending = vec![target.clone()];
        while let Some(cand) = pending.pop() {
            *count += 1;
            if *count > MAX_FILES {
                return Err((None, "ValueError"));
            }
            let meta = fs::symlink_metadata(&cand).map_err(Self::fs_err)?;
            let rel_part = cand.strip_prefix(&target).map_err(|_| (None, "ValueError"))?;
            let key = if rel_part.as_os_str().is_empty() {
                ".".into()
            } else {
                rel_part.to_str().ok_or((None, "ValueError"))?.to_owned()
            };
            if meta.file_type().is_dir() {
                contents.insert(key, json!({"directory": meta.mode() & 0o7777}));
                for child in fs::read_dir(&cand).map_err(Self::fs_err)? {
                    let child_path = child.map_err(Self::fs_err)?.path();
                    let name = child_path.file_name().and_then(|n| n.to_str()).unwrap_or("");
                    let ext = child_path.extension().and_then(|e| e.to_str());
                    if name == "__pycache__" || matches!(ext, Some("pyc" | "pyo")) {
                        continue;
                    }
                    if pending.len() + *count >= MAX_FILES {
                        return Err((None, "ValueError"));
                    }
                    pending.push(child_path);
                }
            } else {
                contents.insert(key, Self::regular(&cand, &meta, bytes, memo.as_deref_mut())?);
            }
        }
        let link = fs::read_link(path).map_err(Self::fs_err)?
            .to_str().ok_or((None, "ValueError"))?.to_owned();
        Ok(json!({
            "link": link, "target": target_rel,
            "permissions": info.mode() & 0o7777, "contents": contents,
        }))
    }

    fn regular(
        path: &Path, info: &fs::Metadata, bytes: &mut u64, memo: Option<&mut HashMap<MemoKey, Value>>,
    ) -> Result<Value, FileErr> {
        if !info.file_type().is_file() {
            return Err((None, "ValueError"));
        }
        *bytes = bytes.checked_add(info.size()).ok_or((None, "ValueError"))?;
        if *bytes > MAX_BYTES {
            return Err((None, "ValueError"));
        }
        let mtime = i128::from(info.mtime()) * 1_000_000_000 + i128::from(info.mtime_nsec());
        let ctime = i128::from(info.ctime()) * 1_000_000_000 + i128::from(info.ctime_nsec());
        let key: MemoKey = (
            path.to_str().ok_or((None, "ValueError"))?.to_owned(),
            info.dev(), info.ino(), info.mode(), info.size(), mtime, ctime,
        );
        if let Some(cached) = memo.as_deref().and_then(|m| m.get(&key)) {
            return Ok(cached.clone());
        }
        let now_ns = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as i128).unwrap_or(0);
        let data = fs::read(path).map_err(Self::fs_err)?;
        let mut sha1 = Sha1::new();
        sha1.update(format!("blob {}\0", data.len()).as_bytes());
        sha1.update(&data);
        let rec = json!({
            "mode": if (info.mode() & 0o111) != 0 { "100755" } else { "100644" },
            "permissions": info.mode() & 0o7777,
            "sha256": format!("{:x}", Sha256::digest(&data)),
            "blob": format!("{:x}", sha1.finalize()),
        });
        if let Some(m) = memo {
            if mtime.max(ctime) < now_ns - RACY_WINDOW_NS {
                m.insert(key, rec.clone());
            }
        }
        Ok(rec)
    }

    pub(super) fn collect_py_files(root: &Path) -> Result<Vec<String>, FileErr> {
        let mut out = Vec::new();
        let mut stack = vec![root.to_path_buf()];
        while let Some(dir) = stack.pop() {
            for entry in fs::read_dir(&dir).map_err(Self::fs_err)? {
                let entry = entry.map_err(Self::fs_err)?;
                let ft = entry.file_type().map_err(Self::fs_err)?;
                let p = entry.path();
                if ft.is_dir() {
                    stack.push(p);
                } else if p.extension().and_then(|e| e.to_str()) == Some("py") {
                    if let Ok(rel) = p.strip_prefix(root) {
                        if let Some(s) = rel.to_str() {
                            out.push(s.to_owned());
                        }
                    }
                }
            }
        }
        out.sort();
        Ok(out)
    }

    fn load_memo(path: &str) -> HashMap<MemoKey, Value> {
        let mut out = HashMap::new();
        let Ok(raw) = fs::read_to_string(path) else { return out; };
        let Ok(Value::Array(items)) = serde_json::from_str::<Value>(&raw) else { return out; };
        for item in items {
            let Some(pair) = item.as_array() else { continue; };
            if pair.len() != 2 || !pair[1].is_object() { continue; }
            let Some(k) = pair[0].as_array() else { continue; };
            if k.len() != 7 { continue; }
            let (Some(p), Some(dev), Some(ino), Some(mode), Some(sz), Some(mt), Some(ct)) = (
                k[0].as_str(), k[1].as_u64(), k[2].as_u64(),
                k[3].as_u64().and_then(|v| u32::try_from(v).ok()), k[4].as_u64(),
                k[5].as_i64().map(i128::from), k[6].as_i64().map(i128::from),
            ) else { continue; };
            out.insert((p.to_owned(), dev, ino, mode, sz, mt, ct), pair[1].clone());
        }
        out
    }

    fn symlinked_parent(root: &Path, path: &Path) -> bool {
        let mut cur = path.parent();
        while let Some(p) = cur {
            if p == root { return false; }
            if fs::symlink_metadata(p).map(|m| m.file_type().is_symlink()).unwrap_or(false) {
                return true;
            }
            cur = p.parent();
        }
        false
    }

    fn fs_err(err: std::io::Error) -> FileErr { (Some(err.raw_os_error().unwrap_or(0)), "OSError") }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overlapping_checker_revalidates_identity_and_bounds_even_on_memo_hits() {
        let root = std::env::temp_dir().canonicalize().unwrap()
            .join(format!("moru-review-{}-{:?}", std::process::id(), std::thread::current().id()));
        fs::create_dir(&root).unwrap();
        let checker = root.join("scripts");
        fs::create_dir(&checker).unwrap();
        let file = checker.join("check.py");
        fs::write(&file, "a = 1").unwrap();
        let meta = fs::symlink_metadata(&file).unwrap();
        let mut scan = ReviewReuseFiles::new(Some(root.join("absent").to_str().unwrap()));
        let first = scan.records(&root, &["scripts/check.py".into()], true).unwrap();
        let name = ["check.py".into()];
        let old = first["scripts/check.py"].clone();
        assert_eq!(scan.records(&checker, &name, false).unwrap()["check.py"], old);

        // Seed an exact hit without waiting for the racy timestamp window.
        let key = (
            file.to_str().unwrap().to_owned(), meta.dev(), meta.ino(), meta.mode(), meta.size(),
            i128::from(meta.mtime()) * 1_000_000_000 + i128::from(meta.mtime_nsec()),
            i128::from(meta.ctime()) * 1_000_000_000 + i128::from(meta.ctime_nsec()),
        );
        scan.memo.as_mut().unwrap().insert(key, json!({"cached": true}));
        assert_eq!(scan.records(&checker, &name, false).unwrap()["check.py"]["cached"], true);
        let mut budget = MAX_BYTES;
        assert!(ReviewReuseFiles::regular(&file, &meta, &mut budget, scan.memo.as_mut()).is_err());

        // Same size, different inode. The previous hit must not mask the edit.
        let replacement = root.join("replacement");
        fs::write(&replacement, "a = 2").unwrap();
        fs::rename(&replacement, &file).unwrap();
        let second = scan.records(&checker, &name, false).unwrap();
        assert_ne!(second["check.py"]["sha256"], old["sha256"]);
        assert_eq!(second, ReviewReuseFiles::new(None).records(&checker, &name, false).unwrap());
        fs::remove_dir_all(root).unwrap();
    }
}
