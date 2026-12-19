//! owner: scoped review Git binding, canonical digest and local unit match.
//! allowed imports: capsule worktree Git helper, std fs/path/collections, SHA-256 and JSON.
//! forbidden imports: Git mutations, authority writes, ledger writes and network.
//! callers/tests: agent_review_scope_inputs and scoped review parity fixtures.
//! verification: born/unborn HEAD, EvidenceInputs hash parity and HEAD^ commit match.
use super::capsule_worktree_signature::WorktreeSignature;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashSet},
    fs,
    io::ErrorKind,
    os::unix::fs::MetadataExt,
    path::{Component, Path, PathBuf},
};

const GIT_BOUND: u64 = 16 * 1024 * 1024;
const MAX_FILES: usize = 5_000;
const MAX_BYTES: u64 = 256 * 1024 * 1024;
const DIFF_OPTS: [&str; 4] = ["--binary", "--no-ext-diff", "--no-textconv", "--no-renames"];

pub(super) struct ReviewScopeInputs;

impl ReviewScopeInputs {
    pub(super) fn binding(payload: &Value) -> Option<Value> {
        let root = Self::canonical_root(payload.get("project")?.as_str()?)?;
        if let Some(files) = payload.get("file_inputs") {
            let paths = Self::paths(files)?;
            let mut identities = Vec::with_capacity(paths.len());
            let digest = Self::capture_files(&root, &paths, Some(&mut identities))?;
            if identities.len() != paths.len() {
                return None;
            }
            return Some(json!({"inputs":identities,"digest":digest}));
        }
        let paths = Self::paths(payload.get("paths")?)?;
        let include_index = payload.get("include_index").and_then(Value::as_bool).unwrap_or(false);
        let (binding, digest) = Self::compute_binding(&root, &paths, include_index)?;
        Some(json!({"binding": binding, "digest": digest}))
    }

    pub(super) fn unit_matches(payload: &Value) -> Option<Value> {
        let root = Self::canonical_root(payload.get("project")?.as_str()?)?;
        let paths = Self::paths(payload.get("paths")?)?;
        let recorded = payload.get("recorded")?.as_object()?;
        let (current_val, _) = Self::compute_binding(&root, &paths, true)?;
        let current = current_val.as_object()?;
        let (_, head_rc) =
            WorktreeSignature::git(&root, &["rev-parse", "--verify", "--quiet", "HEAD"], 1024)?;
        if head_rc != 0 && head_rc != 1 {
            return None;
        }
        let mut staged_args = vec!["diff", "--cached", "--name-only", "-z", "--no-renames"];
        if head_rc == 0 {
            staged_args.push("HEAD");
        }
        staged_args.push("--");
        let staged = Self::git_names(&root, &staged_args)?;
        let recorded_changed = Self::string_vec(recorded.get("changed_paths")?)?;
        if current == recorded {
            return Some(json!({"matched": !staged.is_empty() && staged == recorded_changed}));
        }
        let current_changed = Self::string_vec(current.get("changed_paths")?)?;
        if !staged.is_empty()
            || !current_changed.is_empty()
            || current.get("branch") != recorded.get("branch")
            || current.get("head") != recorded.get("head")
        {
            return Some(json!({"matched": false}));
        }
        let recorded_inputs = Self::string_vec(recorded.get("input_paths")?)?;
        if recorded_inputs.is_empty() {
            return None;
        }
        let refs: Vec<&str> = recorded_inputs.iter().map(String::as_str).collect();
        if recorded.get("files_sha256")?.as_str()? != Self::capture_files(&root, &refs, None)? {
            return Some(json!({"matched": false}));
        }
        let (_, parent_rc) =
            WorktreeSignature::git(&root, &["rev-parse", "--verify", "--quiet", "HEAD^"], 1024)?;
        if parent_rc == 1 {
            return Some(json!({"matched": false}));
        }
        if parent_rc != 0 {
            return None;
        }
        let committed = Self::git_names(
            &root, &["diff", "--name-only", "-z", "--no-renames", "HEAD^", "HEAD", "--"],
        )?;
        let patch = Self::git_diff(&root, &["HEAD^", "HEAD"], &paths)?;
        let patch_sha = format!("{:x}", Sha256::digest(&patch));
        Some(json!({
            "matched": committed == recorded_changed
                && recorded.get("diff_sha256")?.as_str()? == patch_sha,
        }))
    }

    fn compute_binding(root: &Path, paths: &[&str], include_index: bool) -> Option<(Value, String)> {
        let (_, head_rc) =
            WorktreeSignature::git(root, &["rev-parse", "--verify", "--quiet", "HEAD"], 1024)?;
        if head_rc != 0 && head_rc != 1 {
            return None;
        }
        let unborn = head_rc == 1;
        let (changed, diff, branch) = if unborn {
            Self::git_bytes(root, &["symbolic-ref", "-q", "HEAD"])?;
            let mut changed = Self::git_names_with(root, &["diff", "--name-only", "-z", "--no-renames", "--"], paths)?;
            changed.extend(Self::git_names_with(
                root, &["diff", "--cached", "--name-only", "-z", "--no-renames", "--"], paths,
            )?);
            let wt_diff = Self::git_diff(root, &[], paths)?;
            let idx_diff = Self::git_diff(root, &["--cached"], paths)?;
            let mut combined = Vec::with_capacity(8 + idx_diff.len() + wt_diff.len());
            combined.extend_from_slice(&(idx_diff.len() as u64).to_be_bytes());
            combined.extend_from_slice(&idx_diff);
            combined.extend_from_slice(&wt_diff);
            let branch = Self::git_trimmed(root, &["symbolic-ref", "--short", "HEAD"])?;
            (changed, combined, branch)
        } else {
            let changed = Self::git_names_with(
                root, &["diff", "--name-only", "-z", "--no-renames", "HEAD", "--"], paths,
            )?;
            let diff = Self::git_diff(root, &["HEAD"], paths)?;
            let branch = Self::git_trimmed(root, &["rev-parse", "--abbrev-ref", "HEAD"])?;
            (changed, diff, branch)
        };
        let untracked = Self::git_names_with(root, &["ls-files", "--others", "--exclude-standard", "-z", "--"], paths)?;
        let listed = Self::git_names_with(root, &["ls-files", "--cached", "--others", "--exclude-standard", "-z", "--"], paths)?;
        let files: Vec<String> = changed.iter().chain(&listed).cloned().collect::<BTreeSet<_>>().into_iter().collect();
        let changed_paths: Vec<String> = changed.iter().chain(&untracked).cloned().collect::<BTreeSet<_>>().into_iter().collect();
        let refs: Vec<&str> = files.iter().map(String::as_str).collect();
        let files_sha = if refs.is_empty() { format!("{:x}", Sha256::digest(b"")) } else { Self::capture_files(root, &refs, None)? };
        let mut binding = Map::new();
        binding.insert("branch".into(), json!(branch));
        binding.insert("changed_paths".into(), json!(changed_paths));
        binding.insert("diff_sha256".into(), json!(format!("{:x}", Sha256::digest(&diff))));
        binding.insert("files_sha256".into(), json!(files_sha));
        if branch == "HEAD" {
            binding.insert("head".into(), json!(Self::git_trimmed(root, &["rev-parse", "HEAD"])?));
        }
        if include_index {
            let extra: &[&str] = if unborn { &["--cached"] } else { &["--cached", "HEAD"] };
            binding.insert("index_sha256".into(), json!(format!("{:x}", Sha256::digest(&Self::git_diff(root, extra, paths)?))));
        }
        binding.insert("input_paths".into(), json!(files));
        let value = Value::Object(binding);
        let digest = format!("{:x}", Sha256::digest(Self::canonical_ascii(&value).as_bytes()));
        Some((value, digest))
    }

    fn capture_files(
        root: &Path,
        paths: &[&str],
        mut identities: Option<&mut Vec<Value>>,
    ) -> Option<String> {
        if paths.len() > MAX_FILES {
            return None;
        }
        let sorted: BTreeSet<&str> = paths.iter().copied().collect();
        let mut digest = Sha256::new();
        let mut total = 0u64;
        let mut verified_parents: HashSet<PathBuf> = HashSet::new();
        for relative in sorted {
            let rel = Path::new(relative);
            if relative.is_empty() || rel.is_absolute()
                || rel.components().any(|c| matches!(c, Component::ParentDir) || c.as_os_str() == ".git")
            {
                return None;
            }
            let path = root.join(rel);
            if let Ok(meta) = fs::symlink_metadata(&path) {
                if meta.file_type().is_symlink() {
                    let target = fs::read_link(&path).ok()?.to_str()?.to_owned();
                    digest.update(format!("[{}, \"symlink\", {}]", Self::py_ascii(relative), Self::py_ascii(&target)).as_bytes());
                    continue;
                }
            }
            let parent = path.parent()?.to_path_buf();
            if !verified_parents.contains(&parent) {
                if parent.canonicalize().ok().as_deref() != Some(parent.as_path()) || !parent.starts_with(root) {
                    return None;
                }
                verified_parents.insert(parent);
            }
            let before = match fs::symlink_metadata(&path) {
                Ok(meta) => meta,
                Err(err) if err.kind() == ErrorKind::NotFound => {
                    digest.update(format!("[{}, \"missing\"]", Self::py_ascii(relative)).as_bytes());
                    continue;
                }
                Err(_) => return None,
            };
            if !before.file_type().is_file() {
                return None;
            }
            total = total.checked_add(before.size())?;
            if total > MAX_BYTES {
                return None;
            }
            let bytes = fs::read(&path).ok()?;
            let after = fs::symlink_metadata(&path).ok()?;
            if Self::stat_key(&before) != Self::stat_key(&after) {
                return None;
            }
            if let Some(rows) = identities.as_deref_mut() {
                rows.push(json!([relative, Self::stat_key(&before)]));
            }
            let file_hex = format!("{:x}", Sha256::digest(&bytes));
            digest.update(format!("[{}, {}, {}]", Self::py_ascii(relative), before.mode() & 0o7777, Self::py_ascii(&file_hex)).as_bytes());
        }
        Some(format!("{:x}", digest.finalize()))
    }

    fn stat_key(m: &fs::Metadata) -> (u64, u64, u32, u64, i64, i64, i64, i64) {
        (m.dev(), m.ino(), m.mode(), m.size(), m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec())
    }
    fn canonical_root(raw: &str) -> Option<PathBuf> {
        let path = Path::new(raw);
        path.is_absolute().then(|| path.canonicalize().ok()).flatten()
    }
    fn paths(value: &Value) -> Option<Vec<&str>> {
        let items: Vec<&str> = value.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
        (!items.is_empty() && items.len() <= MAX_FILES).then_some(items)
    }
    fn string_vec(value: &Value) -> Option<Vec<String>> {
        value.as_array()?.iter().map(|v| v.as_str().map(str::to_owned)).collect()
    }

    fn git_bytes(root: &Path, args: &[&str]) -> Option<Vec<u8>> {
        let (out, rc) = WorktreeSignature::git(root, args, GIT_BOUND)?;
        (rc == 0).then_some(out)
    }
    fn git_trimmed(root: &Path, args: &[&str]) -> Option<String> {
        Some(String::from_utf8(Self::git_bytes(root, args)?).ok()?.trim().to_owned())
    }
    fn git_diff(root: &Path, extra: &[&str], paths: &[&str]) -> Option<Vec<u8>> {
        let mut args = Vec::with_capacity(2 + DIFF_OPTS.len() + extra.len() + paths.len());
        args.push("diff");
        if extra.first() == Some(&"--cached") {
            args.push("--cached");
            args.extend(DIFF_OPTS);
            args.extend_from_slice(&extra[1..]);
        } else {
            args.extend(DIFF_OPTS);
            args.extend_from_slice(extra);
        }
        args.push("--");
        args.extend_from_slice(paths);
        Self::git_bytes(root, &args)
    }
    fn git_names(root: &Path, args: &[&str]) -> Option<Vec<String>> {
        let text = String::from_utf8(Self::git_bytes(root, args)?).ok()?;
        Some(text.split('\0').filter(|s| !s.is_empty()).map(str::to_owned).collect::<BTreeSet<_>>().into_iter().collect())
    }
    fn git_names_with(root: &Path, prefix: &[&str], paths: &[&str]) -> Option<Vec<String>> {
        let mut args = Vec::with_capacity(prefix.len() + paths.len());
        args.extend_from_slice(prefix);
        args.extend_from_slice(paths);
        Self::git_names(root, &args)
    }

    pub(super) fn canonical_ascii(value: &Value) -> String {
        match value {
            Value::Null => "null".into(),
            Value::Bool(b) => b.to_string(),
            Value::Number(n) => n.to_string(),
            Value::String(s) => Self::py_ascii(s),
            Value::Array(items) => format!("[{}]", items.iter().map(Self::canonical_ascii).collect::<Vec<_>>().join(",")),
            Value::Object(map) => {
                let mut pairs: Vec<(&String, &Value)> = map.iter().collect();
                pairs.sort_by(|a, b| a.0.cmp(b.0));
                format!("{{{}}}", pairs.iter().map(|(k, v)| format!("{}:{}", Self::py_ascii(k), Self::canonical_ascii(v))).collect::<Vec<_>>().join(","))
            }
        }
    }

    pub(super) fn py_ascii(text: &str) -> String {
        let mut out = String::with_capacity(text.len() + 2);
        out.push('"');
        for ch in text.chars() {
            match ch {
                '"' => out.push_str("\\\""), '\\' => out.push_str("\\\\"),
                '\x08' => out.push_str("\\b"), '\x0c' => out.push_str("\\f"),
                '\n' => out.push_str("\\n"), '\r' => out.push_str("\\r"), '\t' => out.push_str("\\t"),
                c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
                c if c.is_ascii() && c != '\x7f' => out.push(c),
                c => {
                    let mut buf = [0u16; 2];
                    for unit in c.encode_utf16(&mut buf) {
                        out.push_str(&format!("\\u{unit:04x}"));
                    }
                }
            }
        }
        out.push('"');
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_python_ascii_strings_and_sorted_canonical_json() {
        assert_eq!(ReviewScopeInputs::py_ascii("\x7f"), r#""\u007f""#);
        assert_eq!(ReviewScopeInputs::py_ascii("café.jsx"), "\"caf\\u00e9.jsx\"");
        assert_eq!(
            ReviewScopeInputs::canonical_ascii(&json!({"b": "é", "a": [1, true]})),
            "{\"a\":[1,true],\"b\":\"\\u00e9\"}"
        );
    }
}
