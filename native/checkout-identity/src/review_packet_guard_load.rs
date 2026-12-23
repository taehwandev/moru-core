//! owner: source-only review packet disclosure guard and bounded HEAD/worktree loader.
//! allowed imports: read_process status capture, std fs/os/path/collections/process, sha2 and JSON.
//! forbidden imports: Git mutations, source execution, provider calls and verification authority.
//! callers/tests: agent_review_packet and packet disclosure/privacy parity fixtures.
//! verification: secret/symlink/ignored/untracked rejection, O_NOFOLLOW reads and line budgets.
use crate::read_process::status::capture_status;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, OpenOptions},
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::Duration,
};

#[path = "review_snapshot_prefix.rs"]
mod snapshot_prefix;

#[path = "review_related_snapshot.rs"]
mod related_snapshot;

const MAX_SOURCE_BYTES: usize = 256 * 1024;
const MAX_FIELD: usize = 300;
const MAX_REPLY_BYTES: usize = 900 * 1024;
const SECRET_NAMES: [&str; 7] = [
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
];
const SECRET_SUFFIXES: [&str; 6] = [".env", ".pem", ".key", ".p12", ".pfx", ".keystore"];

pub(super) struct ReviewPacketGuardLoad;

impl ReviewPacketGuardLoad {
    pub(super) fn run(payload: &Value) -> Option<Value> {
        let root = Self::canonical_root(payload.get("project")?.as_str()?)?;
        let targets = payload.get("targets")?.as_array()?;
        if targets.is_empty() || targets.len() > 64 {
            return None;
        }
        let mut parsed_targets = Vec::with_capacity(targets.len());
        for row in targets {
            let pair = row.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            parsed_targets.push((pair[0].as_str()?, pair[1].as_str()?));
        }
        let (_, wt_rc) = Self::git(&root, &["rev-parse", "--is-inside-work-tree"], true, 4096)?;
        if wt_rc != 0 {
            return Some(Self::err(
                "git rev-parse failed; project must be a readable Git work tree",
            ));
        }
        for &(label, rel) in &parsed_targets {
            if let Err(msg) = Self::guard(&root, label, rel) {
                return Some(Self::err(&msg));
            }
        }
        let head = match payload.get("head") {
            Some(Value::String(h)) => Some(h.clone()),
            Some(Value::Null)
                if payload.get("head_pinned").and_then(Value::as_bool) == Some(true) =>
            {
                None
            }
            _ => match Self::resolve_head(&root) {
                Ok(h) => h,
                Err(msg) => return Some(Self::err(&msg)),
            },
        };
        if let Some(role) = payload.get("related") {
            if !payload.get("head_pinned")?.as_bool()?
                || !(payload.get("head")?.is_null() || payload.get("head")?.is_string())
            {
                return None;
            }
            if role == "finding" && parsed_targets.len() > 1 {
                return Self::finding_entries(&parsed_targets, head.as_deref(), |rel| {
                    Self::load_one(&root, rel, head.as_deref()).ok()
                });
            }
            let &[(label, rel)] = parsed_targets.as_slice() else {
                return None;
            };
            if role.as_str()? != label || !matches!(label, "local contract" | "finding") {
                return None;
            }
            return match Self::load_one(&root, rel, head.as_deref()) {
                Ok(item) => related_snapshot::related(label, head.as_deref(), item),
                Err(error) => Some(Self::err(&error)),
            };
        }
        // Only group replies after every target has passed the same guard.
        snapshot_prefix::collect(
            &parsed_targets,
            head.as_deref(),
            payload.get("allow_prefix") == Some(&Value::Bool(true)),
            |rel| Self::load_one(&root, rel, head.as_deref()),
        )
    }

    fn finding_entries(
        targets: &[(&str, &str)],
        head: Option<&str>,
        mut load: impl FnMut(&str) -> Option<Value>,
    ) -> Option<Value> {
        let mut seen = std::collections::BTreeSet::new();
        if !(2..=50).contains(&targets.len())
            || targets
                .iter()
                .any(|&(label, rel)| label != "finding" || !seen.insert(rel))
            || head.is_some_and(|sha| {
                !matches!(sha.len(), 40 | 64)
                    || !sha.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
            })
        {
            return None;
        }
        // Discard both bodies before loading the next source. No partial pages.
        let mut entries = Vec::with_capacity(targets.len());
        for &(label, rel) in targets {
            let mut row = related_snapshot::related(label, head, load(rel)?)?;
            entries.push(row["entry"].take());
        }
        let reply = json!({"head": head, "entries": entries});
        (serde_json::to_vec(&reply).ok()?.len() <= MAX_REPLY_BYTES).then_some(reply)
    }

    fn resolve_head(root: &Path) -> Result<Option<String>, String> {
        let Some((out, rc)) = Self::git(
            root,
            &["rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
            true,
            1024,
        ) else {
            return Err("git could not run in the project directory or timed out".into());
        };
        if !matches!(rc, 0 | 1 | 128) {
            return Err("git rev-parse failed; project must be a readable Git work tree".into());
        }
        if rc != 0 {
            return Ok(None);
        }
        let head = String::from_utf8_lossy(&out).trim().to_owned();
        if !matches!(head.len(), 40 | 64)
            || !head.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err("git rev-parse failed; project must be a readable Git work tree".into());
        }
        Ok(Some(head))
    }

    fn guard(root: &Path, label: &str, rel: &str) -> Result<(), String> {
        if rel.is_empty() || rel.chars().count() > MAX_FIELD || rel.chars().any(char::is_control) {
            return Err(format!("{label}: expected a printable repo-relative path"));
        }
        let parts: Vec<&str> = rel.split('/').collect();
        if rel.starts_with('~')
            || rel.contains('\\')
            || rel.contains(':')
            || parts
                .iter()
                .any(|p| p.is_empty() || *p == "." || *p == "..")
        {
            return Err(format!(
                "{label}: path must be normalized, repo-relative and free of '..'"
            ));
        }
        for part in &parts {
            let lower = part.to_ascii_lowercase();
            if lower == ".git"
                || lower.starts_with(".env")
                || SECRET_NAMES.contains(&lower.as_str())
                || SECRET_SUFFIXES.iter().any(|s| lower.ends_with(s))
            {
                return Err(format!(
                    "{label}: .git, env-like and credential paths are not allowed"
                ));
            }
        }
        let mut current = root.to_path_buf();
        for part in &parts {
            current.push(part);
            if fs::symlink_metadata(&current)
                .map(|m| m.file_type().is_symlink())
                .unwrap_or(false)
            {
                return Err(format!("{label}: symlinks are not allowed"));
            }
        }
        let exists = fs::symlink_metadata(&current);
        let resolved = match &exists {
            Ok(_) => current.canonicalize().map_err(|_| {
                format!("{label}: path escapes the project or is not a regular file")
            })?,
            Err(_) => {
                let mut ancestor = current.clone();
                let mut tail = Vec::new();
                while !ancestor.exists() {
                    tail.push(
                        ancestor
                            .file_name()
                            .ok_or_else(|| {
                                format!(
                                    "{label}: path escapes the project or is not a regular file"
                                )
                            })?
                            .to_os_string(),
                    );
                    ancestor = ancestor
                        .parent()
                        .ok_or_else(|| {
                            format!("{label}: path escapes the project or is not a regular file")
                        })?
                        .to_path_buf();
                }
                let mut base = ancestor.canonicalize().map_err(|_| {
                    format!("{label}: path escapes the project or is not a regular file")
                })?;
                for seg in tail.into_iter().rev() {
                    base.push(seg);
                }
                base
            }
        };
        if !resolved.starts_with(root) || exists.as_ref().is_ok_and(|m| !m.file_type().is_file()) {
            return Err(format!(
                "{label}: path escapes the project or is not a regular file"
            ));
        }
        let (_, ign_rc) = Self::git(
            root,
            &["check-ignore", "-q", "--no-index", "--", rel],
            false,
            4096,
        )
        .ok_or_else(|| "git could not run in the project directory or timed out".to_owned())?;
        if ign_rc == 0 {
            return Err(format!("{label}: path is ignored by Git"));
        }
        if ign_rc != 1 {
            return Err("git check-ignore failed; project must be a readable Git work tree".into());
        }
        let (st_out, st_rc) = Self::git(
            root,
            &["ls-files", "--stage", "-z", "--", rel],
            true,
            64 * 1024,
        )
        .ok_or_else(|| "git could not run in the project directory or timed out".to_owned())?;
        if st_rc != 0 {
            return Err("git ls-files failed; project must be a readable Git work tree".into());
        }
        let mut modes = Self::extract_modes(&st_out, rel);
        if modes.is_empty() && exists.is_err() {
            let (tr_out, tr_rc) =
                Self::git(root, &["ls-tree", "-z", "HEAD", "--", rel], true, 64 * 1024)
                    .ok_or_else(|| {
                        "git could not run in the project directory or timed out".to_owned()
                    })?;
            if tr_rc != 0 {
                return Err("git ls-tree failed; project must be a readable Git work tree".into());
            }
            modes = Self::extract_modes(&tr_out, rel);
        }
        if modes.is_empty() || modes.iter().any(|m| m != "100644" && m != "100755") {
            return Err(format!("{label}: path is not a Git-tracked regular file"));
        }
        Ok(())
    }

    // Read one extra byte so a file that grew after the size check is still declined.
    fn read_selected_file(path: &Path) -> Result<Vec<u8>, String> {
        const UNREADABLE: &str = "a selected file could not be read";
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)
            .map_err(|_| UNREADABLE.to_owned())?;
        if !file
            .metadata()
            .map_err(|_| UNREADABLE.to_owned())?
            .is_file()
        {
            return Err(UNREADABLE.into());
        }
        let mut raw = Vec::new();
        file.take((MAX_SOURCE_BYTES + 1) as u64)
            .read_to_end(&mut raw)
            .map_err(|_| UNREADABLE.to_owned())?;
        Ok(raw)
    }

    fn load_one(root: &Path, rel: &str, head: Option<&str>) -> Result<Value, String> {
        let full = root.join(rel);
        let lstat = fs::symlink_metadata(&full);
        let exists = lstat.is_ok();
        let (mut data, mut current, mut reason, mut digest): (
            Option<Vec<u8>>,
            Option<String>,
            Option<&str>,
            Option<String>,
        ) = if exists {
            (None, None, Some("oversize"), None)
        } else {
            (Some(Vec::new()), Some(String::new()), None, None)
        };
        if let Ok(meta) = lstat {
            if meta.size() <= MAX_SOURCE_BYTES as u64 {
                let raw = Self::read_selected_file(&full)?;
                if raw.len() <= MAX_SOURCE_BYTES {
                    let sha = format!("{:x}", Sha256::digest(&raw));
                    let decoded = Self::decode_utf8_sig(&raw);
                    reason = if decoded.is_none() {
                        Some("binary")
                    } else {
                        None
                    };
                    current = decoded;
                    data = Some(raw);
                    digest = Some(sha);
                }
            }
        }
        let mut head_sha256: Option<String> = None;
        let mut blob: Option<Vec<u8>> = None;
        let mut previous: Option<String> = Some(String::new());
        let mut in_head = false;
        if let Some(h) = head {
            let spec = format!("{h}:./{rel}");
            let (sz_out, sz_rc) = Self::git(root, &["cat-file", "-s", &spec], true, 1024)
                .ok_or_else(|| {
                    "git could not run in the project directory or timed out".to_owned()
                })?;
            if !matches!(sz_rc, 0 | 1 | 128) {
                return Err("git cat-file failed; project must be a readable Git work tree".into());
            }
            in_head = sz_rc == 0;
            if in_head {
                let sz: usize = String::from_utf8_lossy(&sz_out).trim().parse().unwrap_or(0);
                if sz > MAX_SOURCE_BYTES {
                    previous = None;
                    reason = reason.or(Some("head_oversize"));
                } else {
                    let (b_out, b_rc) = Self::git(
                        root,
                        &["cat-file", "blob", &spec],
                        true,
                        (MAX_SOURCE_BYTES + 1) as u64,
                    )
                    .ok_or_else(|| {
                        "git could not run in the project directory or timed out".to_owned()
                    })?;
                    if b_rc != 0 {
                        return Err(
                            "git cat-file failed; project must be a readable Git work tree".into(),
                        );
                    }
                    if b_out.len() > MAX_SOURCE_BYTES {
                        previous = None;
                        reason = reason.or(Some("head_oversize"));
                    } else {
                        head_sha256 = Some(format!("{:x}", Sha256::digest(&b_out)));
                        previous = Self::decode_utf8_sig(&b_out);
                        if previous.is_none() {
                            reason = reason.or(Some("head_binary"));
                        }
                        blob = Some(b_out);
                    }
                }
            }
        }
        let status = if !exists {
            if in_head {
                "deleted"
            } else {
                reason = Some("missing_in_worktree_and_head");
                "missing"
            }
        } else if !in_head {
            "added"
        } else if blob.is_some() && blob == data {
            "unchanged"
        } else {
            "modified"
        };
        if current
            .as_deref()
            .is_some_and(|t| t.matches('\n').count() > 4096)
            || previous
                .as_deref()
                .is_some_and(|t| t.matches('\n').count() > 4096)
        {
            current = None;
            previous = None;
            reason = Some("source_line_budget");
        }
        let entry = json!({
            "path": rel, "status": status,
            "bytes": if exists { data.as_ref().map(Vec::len) } else { None },
            "sha256": if exists { digest } else { None },
            "head_sha256": head_sha256,
        });
        Ok(json!({"entry": entry, "current": current, "previous": previous, "reason": reason}))
    }

    fn decode_utf8_sig(raw: &[u8]) -> Option<String> {
        if raw.contains(&0) {
            return None;
        }
        let text = std::str::from_utf8(raw).ok()?;
        Some(text.strip_prefix('\u{feff}').unwrap_or(text).to_owned())
    }

    fn extract_modes(stdout: &[u8], rel: &str) -> Vec<String> {
        String::from_utf8_lossy(stdout)
            .split('\0')
            .filter_map(|item| {
                let (meta, path) = item.split_once('\t')?;
                (path == rel).then(|| meta.split_once(' ').map_or(meta, |(m, _)| m).to_owned())
            })
            .collect()
    }

    fn canonical_root(raw: &str) -> Option<PathBuf> {
        let p = Path::new(raw);
        p.is_absolute().then(|| p.canonicalize().ok()).flatten()
    }
    fn err(msg: &str) -> Value {
        json!({"error": msg})
    }

    fn git(
        root: &Path,
        args: &[&str],
        literal_pathspecs: bool,
        bound: u64,
    ) -> Option<(Vec<u8>, i32)> {
        let mut cmd = Command::new("git");
        cmd.current_dir(root).arg("--no-optional-locks");
        if literal_pathspecs {
            cmd.arg("--literal-pathspecs");
        }
        cmd.args(["-c", "core.fsmonitor=false"])
            .args(args)
            .stdin(Stdio::null())
            .env("GIT_OPTIONAL_LOCKS", "0")
            .env("GIT_TERMINAL_PROMPT", "0")
            .env("LC_ALL", "C");
        let (out, _, status) =
            capture_status(&mut cmd, Duration::from_secs(20), Some(bound), None).ok()??;
        Some((out, status.code()?))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finding_batch_returns_only_ordered_metadata_or_nothing() {
        let targets = [("finding", "z.py"), ("finding", "a.py")];
        let load = |rel: &str| {
            Some(json!({
                "entry": {"path": rel, "status": "added"}, "reason": null,
                "current": "private body", "previous": "private baseline"
            }))
        };
        let sha = "a".repeat(40);
        for head in [None, Some(sha.as_str())] {
            let batch = ReviewPacketGuardLoad::finding_entries(&targets, head, load);
            assert_eq!(
                batch,
                Some(json!({"head":head, "entries":[
                    {"path":"z.py","status":"added"}, {"path":"a.py","status":"added"}
                ]}))
            );
        }
        let refused = ReviewPacketGuardLoad::finding_entries(&targets, None, |rel| {
            if rel == "a.py" {
                None
            } else {
                load(rel)
            }
        });
        assert!(refused.is_none());
        for invalid in [[targets[0]; 2], [targets[0], ("local contract", "a.py")]] {
            assert!(ReviewPacketGuardLoad::finding_entries(&invalid, None, |_| panic!()).is_none());
        }
        assert!(
            ReviewPacketGuardLoad::finding_entries(&targets, Some("HEAD"), |_| panic!()).is_none()
        );
    }

    #[test]
    fn selected_file_refuses_links_and_keeps_only_one_oversize_byte() {
        let root = std::env::temp_dir().join(format!("moru-selected-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let source = root.join("selected");
        let link = root.join("link");
        fs::write(&source, b"entry").unwrap();
        std::os::unix::fs::symlink(&source, &link).unwrap();
        assert_eq!(
            ReviewPacketGuardLoad::read_selected_file(&source).unwrap(),
            b"entry"
        );
        assert!(ReviewPacketGuardLoad::read_selected_file(&link).is_err());
        assert!(ReviewPacketGuardLoad::read_selected_file(&root).is_err());
        fs::write(&source, vec![1u8; MAX_SOURCE_BYTES + 2]).unwrap();
        let bounded = ReviewPacketGuardLoad::read_selected_file(&source).unwrap();
        fs::remove_file(link).unwrap();
        fs::remove_file(source).unwrap();
        fs::remove_dir(root).unwrap();
        assert_eq!(bounded.len(), MAX_SOURCE_BYTES + 1);
    }
}
