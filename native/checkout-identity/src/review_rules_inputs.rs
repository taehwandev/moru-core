//! owner: conservative content binding for a separate shared review-rules checkout.
//! allowed imports: capsule worktree signature, std, Darwin descriptor queries, SHA-256 and JSON.
//! forbidden imports: Git mutations, lifecycle authority, policy overrides and network.
//! callers/tests: agent_review_rules_inputs and review rules digest parity fixtures.
//! verification: dual SHA-256 digests, TOCTOU lstat stability and symlink/budget rejection.
use super::capsule_worktree_signature::WorktreeSignature;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashSet},
    fs,
    io::{ErrorKind, Read},
    os::unix::fs::MetadataExt,
    path::{Component, Path, PathBuf},
};

const MAX_RULES_BYTES: i64 = 64 * 1024 * 1024;
const GIT_BOUND: u64 = 8 * 1024 * 1024;
const ADMISSION_ONLY: [&str; 5] = [
    "scripts/claude_bash_http.py", "scripts/claude_bash_readonly.py",
    "scripts/claude_bash_git.py", "scripts/claude_bash_paths.py",
    "scripts/claude_bash_syntax.py",
];

pub(super) struct ReviewRulesInputs;

#[derive(Debug, PartialEq)]
enum IndexRow<'a> {
    Untracked(&'a str),
    Tracked { name: &'a str, entry: &'a str },
}

impl ReviewRulesInputs {
    pub(super) fn digests(payload: &Value) -> Option<Value> {
        let project = Path::new(payload.get("project")?.as_str()?);
        let rules = Path::new(payload.get("rules")?.as_str()?);
        if !project.is_absolute() || !rules.is_absolute() {
            return None;
        }
        let rules_resolved = rules.canonicalize().ok()?;
        let project_root = Self::repo_root(project)?;
        let rules_root = Self::repo_root(&rules_resolved)?;
        if project_root == rules_root || rules_root != rules_resolved {
            return Some(Self::none_result());
        }
        let required_docs: HashSet<&str> = match payload.get("required_docs") {
            None | Some(Value::Null) => HashSet::new(),
            Some(Value::Array(items)) => items.iter().map(Value::as_str).collect::<Option<_>>()?,
            Some(_) => return None,
        };
        let (before, signature) = match (
            payload.get("observed_head").and_then(Value::as_str),
            payload.get("observed_signature").and_then(Value::as_str),
        ) {
            (Some(head), Some(sig)) if !head.is_empty() && !sig.is_empty() => {
                (head.to_owned(), sig.to_owned())
            }
            _ => (Self::head(&rules_resolved)?, Self::worktree_signature(&rules_resolved)?),
        };
        let mut paths = BTreeSet::new();
        let mut digest = Sha256::new();
        digest.update(b"review-rules-inputs-v1\0");
        let mut protected = (!required_docs.is_empty()).then(|| {
            let mut hasher = Sha256::new();
            hasher.update(b"review-protected-inputs-v1\0");
            hasher
        });
        if let Some(prot) = protected.as_mut() {
            if !Self::bind_git_entries(
                &rules_resolved, &before, &required_docs, &mut digest, prot, &mut paths,
            )? {
                return Some(Self::none_result());
            }
        } else {
            let (stdout, rc) = WorktreeSignature::git(
                &rules_resolved, &["ls-files", "-z", "--cached", "--others", "--exclude-standard"], GIT_BOUND,
            )?;
            if rc != 0 {
                return Some(Self::none_result());
            }
            let listing = String::from_utf8(stdout).ok()?;
            paths.extend(listing.split('\0').filter(|name| !name.is_empty()).map(str::to_owned));
        }
        let mut budget = MAX_RULES_BYTES;
        let mut buffer = Vec::new();
        for name in &paths {
            let included = !Self::admission_or_test(name);
            if !included && protected.is_none() {
                continue;
            }
            let Some((value, executable)) = Self::hash_file(&rules_resolved, name, &mut budget, &mut buffer) else {
                return Some(Self::none_result());
            };
            let mut entry = Vec::with_capacity(name.len() + 1 + value.len());
            entry.extend_from_slice(name.as_bytes());
            entry.push(0);
            entry.extend_from_slice(&value);
            if included {
                digest.update(&entry);
            }
            if let Some(prot) = protected.as_mut() {
                if executable || !Self::optional_document(name, &required_docs) {
                    prot.update(&entry);
                }
            }
        }
        if Self::head(&rules_resolved).as_deref() != Some(before.as_str())
            || Self::worktree_signature(&rules_resolved).as_deref() != Some(signature.as_str())
        {
            return Some(Self::none_result());
        }
        Some(json!({
            "digest": format!("{:x}", digest.finalize()),
            "protected": protected.map(|hasher| format!("{:x}", hasher.finalize())),
        }))
    }
}

impl ReviewRulesInputs {
    fn hash_file(
        rules: &Path, name: &str, budget: &mut i64, buffer: &mut Vec<u8>,
    ) -> Option<(Vec<u8>, bool)> {
        let rel = Path::new(name);
        if rel.is_absolute() || rel.components().any(|part| matches!(part, Component::ParentDir)) {
            return None;
        }
        let path = rules.join(rel);
        match fs::symlink_metadata(&path) {
            Err(err) if err.kind() == ErrorKind::NotFound => Some((b"deleted\0".to_vec(), false)),
            Err(_) => None,
            Ok(info) => {
                if !info.file_type().is_file() {
                    return None;
                }
                *budget -= i64::try_from(info.size()).ok()?;
                if *budget < 0 {
                    return None;
                }
                let mut file = Self::open_regular(&path)?;
                if Self::stat_key(&info) != Self::stat_key(&file.metadata().ok()?) {
                    return None;
                }
                let len = usize::try_from(info.size()).ok()?;
                if buffer.len() <= len {
                    buffer.resize(len + 1, 0);
                }
                // One extra byte detects growth. Never digest a short read or a stale tail.
                if file.read(&mut buffer[..=len]).ok()? != len {
                    return None;
                }
                let after = fs::symlink_metadata(&path).ok()?;
                // Python's stat_result tuple also compares whole-second access times.
                if Self::stat_key(&info) != Self::stat_key(&after) || info.atime() != after.atime() {
                    return None;
                }
                let content = Sha256::digest(&buffer[..len]);
                let mut encoded = format!("{}\0", info.mode() & 0o7777).into_bytes();
                encoded.extend_from_slice(content.as_slice());
                Some((encoded, (info.mode() & 0o111) != 0))
            }
        }
    }

    fn open_regular(path: &Path) -> Option<fs::File> {
        use std::os::unix::fs::OpenOptionsExt;
        let parent = path.parent()?;
        let mut options = fs::File::options();
        options.read(true);
        #[cfg(target_os = "macos")]
        {
            use std::os::{fd::AsRawFd, unix::ffi::OsStrExt};
            // Refuse links at every component, including the leaf. Check the
            // kernel's spelling as well, even on a case-insensitive volume.
            let opened = options.custom_flags(libc::O_NOFOLLOW_ANY | libc::O_NONBLOCK).open(path);
            match opened {
                Ok(file) => {
                    let mut full = [0u8; libc::PATH_MAX as usize];
                    // SAFETY: file owns the live descriptor and F_GETPATH writes
                    // at most PATH_MAX bytes to the supplied writable buffer.
                    let rc = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETPATH, full.as_mut_ptr()) };
                    if rc == 0 && full.split(|b| *b == 0).next() == Some(path.as_os_str().as_bytes()) {
                        return Some(file);
                    }
                    // A hard link may report a different name.
                    return (parent.canonicalize().ok()? == parent).then_some(file);
                }
                Err(err) if matches!(err.raw_os_error(), Some(libc::EINVAL | libc::ENOTSUP)) => {}
                Err(_) => return None,
            }
        }
        if parent.canonicalize().ok()? != parent {
            return None;
        }
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path).ok()
    }
}

impl ReviewRulesInputs {
    fn none_result() -> Value {
        json!({"digest": Value::Null, "protected": Value::Null})
    }

    fn repo_root(path: &Path) -> Option<PathBuf> {
        let (stdout, rc) = WorktreeSignature::git(path, &["rev-parse", "--show-toplevel"], 64 * 1024)?;
        if rc != 0 {
            return None;
        }
        let text = String::from_utf8(stdout).ok()?;
        let trimmed = text.trim();
        (!trimmed.is_empty()).then(|| Path::new(trimmed).canonicalize().ok()).flatten()
    }

    fn head(root: &Path) -> Option<String> {
        let (stdout, rc) = WorktreeSignature::git(root, &["rev-parse", "HEAD"], 1024)?;
        (rc == 0).then(|| String::from_utf8(stdout).ok().map(|s| s.trim().to_owned())).flatten()
    }

    fn worktree_signature(root: &Path) -> Option<String> {
        let result = WorktreeSignature::capture(&json!({
            "path": root.to_str()?, "max_files": 5_000u64,
            "max_bytes": 256u64 * 1024 * 1024, "strong": false, "excluded": Value::Null,
        }))?;
        Some(result.get("signature")?.as_str()?.to_owned())
    }
}

impl ReviewRulesInputs {
    // A filename can itself look like a stage record. Only Git's -t tag
    // distinguishes an untracked path, even when it contains tabs or LF.
    fn index_row(row: &str) -> Option<IndexRow<'_>> {
        let (tag, entry) = row.split_once(' ')?;
        if tag == "?" {
            return (!entry.is_empty()).then_some(IndexRow::Untracked(entry));
        }
        let (metadata, name) = entry.split_once('\t')?;
        let (mode, rest) = metadata.split_once(' ')?;
        let (oid, stage) = rest.split_once(' ')?;
        if name.is_empty() || mode.len() != 6 || !mode.bytes().all(|b| matches!(b, b'0'..=b'7'))
            || !matches!(oid.len(), 40 | 64) || !oid.bytes().all(|b| b.is_ascii_hexdigit())
            || !matches!((tag, stage), ("H" | "S", "0") | ("M", "1" | "2" | "3"))
        {
            return None;
        }
        Some(IndexRow::Tracked { name, entry })
    }

    fn bind_git_entries(
        rules: &Path, head: &str, required_docs: &HashSet<&str>,
        digest: &mut Sha256, protected: &mut Sha256, paths: &mut BTreeSet<String>,
    ) -> Option<bool> {
        let tree = ["ls-tree", "-rz", head];
        let listing = ["ls-files", "--stage", "--others", "--exclude-standard", "-t", "-z"];
        for args in [tree.as_slice(), listing.as_slice()] {
            let label = [args[0].as_bytes(), b"\0"].concat();
            digest.update(&label);
            protected.update(&label);
            let (stdout, rc) = WorktreeSignature::git(rules, args, GIT_BOUND)?;
            if rc != 0 && args[0] == "ls-tree" {
                return Some(false);
            }
            if rc != 0 || (!stdout.is_empty() && !stdout.ends_with(b"\0")) {
                return None;
            }
            for row in std::str::from_utf8(&stdout).ok()?.split_terminator('\0') {
                let entry = if args[0] == "ls-files" {
                    match Self::index_row(row)? {
                        IndexRow::Untracked(name) => {
                            paths.insert(name.to_owned());
                            continue;
                        }
                        IndexRow::Tracked { name, entry } => {
                            paths.insert(name.to_owned());
                            entry
                        }
                    }
                } else {
                    row
                };
                let (metadata, name) = entry.split_once('\t')?;
                if !Self::admission_or_test(name) {
                    digest.update(entry.as_bytes());
                    digest.update(b"\0");
                }
                if !metadata.starts_with("100644 ") || !Self::optional_document(name, required_docs) {
                    protected.update(entry.as_bytes());
                    protected.update(b"\0");
                }
            }
        }
        Some(true)
    }
}

impl ReviewRulesInputs {
    fn admission_or_test(name: &str) -> bool {
        ADMISSION_ONLY.contains(&name) || name.starts_with("tests/")
    }

    fn optional_document(name: &str, required_docs: &HashSet<&str>) -> bool {
        let path = Path::new(name);
        if path.extension().and_then(|e| e.to_str()) != Some("md") || required_docs.contains(name) {
            return false;
        }
        if matches!(
            path.file_name().and_then(|f| f.to_str()),
            Some("AGENTS.md" | "AGENTS.override.md" | "CLAUDE.md" | "CODEX.md")
        ) {
            return false;
        }
        !path.iter().any(|part| {
            let text = part.to_str().unwrap_or("");
            text.starts_with('.')
                || matches!(
                    text,
                    "scripts" | "native" | "hooks" | "hook" | "workflows" | "workflow" | "commands"
                )
        })
    }

    fn stat_key(m: &fs::Metadata) -> (u64, u64, u32, u64, u32, u32, u64, i64, i64, i64, i64) {
        (m.dev(), m.ino(), m.mode(), m.nlink(), m.uid(), m.gid(), m.size(),
         m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn reads_each_file_even_after_mtime_restore_and_refuses_links() {
        let dir = std::env::temp_dir().canonicalize().unwrap()
            .join(format!("review-input-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("entry");
        let mut buffer = vec![42; 512];
        let mut read = |name: &str, mut budget: i64| {
            ReviewRulesInputs::hash_file(&dir, name, &mut budget, &mut buffer)
        };
        fs::write(&path, b"first").unwrap();
        let modified = path.metadata().unwrap().modified().unwrap();
        let first = read("entry", 5).unwrap();
        fs::write(&path, b"other").unwrap();
        fs::File::options().write(true).open(&path).unwrap().set_modified(modified).unwrap();
        let second = read("entry", 5).unwrap();
        assert_ne!(first, second);
        assert!(second.0.ends_with(&Sha256::digest(b"other")));
        assert!(read("entry", 4).is_none());
        let times = fs::FileTimes::new().set_accessed(std::time::UNIX_EPOCH);
        fs::File::options().write(true).open(&path).unwrap().set_times(times).unwrap();
        let before = path.metadata().unwrap().atime();
        let observed = read("entry", 5);
        // Some filesystems never update access times on read.
        if path.metadata().unwrap().atime() != before {
            assert!(observed.is_none());
        } else {
            assert_eq!(observed.unwrap(), second);
        }
        fs::write(&path, b"").unwrap();
        assert!(read("entry", 0).unwrap().0.ends_with(&Sha256::digest(b"")));
        symlink(&path, dir.join("link")).unwrap();
        symlink(&dir, dir.join("parent")).unwrap();
        assert!(read("link", 5).is_none());
        assert!(read("parent/entry", 5).is_none());
        assert!(read("../entry", 5).is_none());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn inventory_preserves_index_bytes_and_rejects_uncertain_tags() {
        let name = "H 100644 fake 0\tpath\n?";
        assert_eq!(ReviewRulesInputs::index_row(&format!("? {name}")), Some(IndexRow::Untracked(name)));
        for (tag, stage) in [("H", "0"), ("S", "0"), ("M", "1"), ("M", "2"), ("M", "3")] {
            let entry = format!("100644 {} {stage}\t{name}", "a".repeat(40));
            assert_eq!(
                ReviewRulesInputs::index_row(&format!("{tag} {entry}")),
                Some(IndexRow::Tracked { name, entry: &entry })
            );
        }
        let oid = "a".repeat(64);
        for row in [
            "?", "? ", "H unknown", "H 100644 abc 0\tx", &format!("X 100644 {oid} 0\tx"),
            &format!("M 100644 {oid} 0\tx"), &format!("H 100644 {oid} 2\tx"),
            &format!("H 100644 {oid} 0\t"), &format!("H 10064X {oid} 0\tx"),
        ] {
            assert_eq!(ReviewRulesInputs::index_row(row), None);
        }
    }

    #[test]
    fn classifies_optional_documents_and_admission_paths() {
        let required: HashSet<&str> = ["docs/required.md"].into_iter().collect();
        assert!(ReviewRulesInputs::admission_or_test("tests/test_any.py"));
        assert!(ReviewRulesInputs::admission_or_test("scripts/claude_bash_readonly.py"));
        assert!(!ReviewRulesInputs::admission_or_test("scripts/agent_review_hook.py"));
        assert!(ReviewRulesInputs::optional_document("docs/guide.md", &required));
        assert!(!ReviewRulesInputs::optional_document("docs/required.md", &required));
        assert!(!ReviewRulesInputs::optional_document("AGENTS.md", &required));
        assert!(!ReviewRulesInputs::optional_document("workflows/skill.md", &required));
        assert!(!ReviewRulesInputs::optional_document(".hidden/note.md", &required));
    }
}
