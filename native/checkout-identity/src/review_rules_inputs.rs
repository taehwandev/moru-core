//! owner: conservative content binding for a separate shared review-rules checkout.
//! allowed imports: capsule worktree signature, std filesystem/collections, SHA-256 and JSON.
//! forbidden imports: Git mutations, lifecycle authority, policy overrides and network.
//! callers/tests: agent_review_rules_inputs and review rules digest parity fixtures.
//! verification: dual SHA-256 digests, TOCTOU lstat stability and symlink/budget rejection.
use super::capsule_worktree_signature::WorktreeSignature;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashSet},
    fs,
    io::ErrorKind,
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
        let (ls_out, ls_rc) = WorktreeSignature::git(
            &rules_resolved,
            &["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            GIT_BOUND,
        )?;
        if ls_rc != 0 {
            return Some(Self::none_result());
        }
        let paths: BTreeSet<String> = String::from_utf8(ls_out)
            .ok()?
            .split('\0')
            .filter(|name| !name.is_empty())
            .map(str::to_owned)
            .collect();
        let mut digest = Sha256::new();
        digest.update(b"review-rules-inputs-v1\0");
        let mut protected = (!required_docs.is_empty()).then(|| {
            let mut hasher = Sha256::new();
            hasher.update(b"review-protected-inputs-v1\0");
            hasher
        });
        if let Some(prot) = protected.as_mut() {
            if !Self::bind_git_entries(&rules_resolved, &before, &required_docs, &mut digest, prot)? {
                return Some(Self::none_result());
            }
        }
        let mut budget = MAX_RULES_BYTES;
        for name in &paths {
            let included = !Self::admission_or_test(name);
            if !included && protected.is_none() {
                continue;
            }
            let Some((value, executable)) = Self::hash_file(&rules_resolved, name, &mut budget) else {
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

    fn hash_file(rules: &Path, name: &str, budget: &mut i64) -> Option<(Vec<u8>, bool)> {
        let rel = Path::new(name);
        if rel.is_absolute() || rel.components().any(|part| matches!(part, Component::ParentDir)) {
            return None;
        }
        let path = rules.join(rel);
        match fs::symlink_metadata(&path) {
            Err(err) if err.kind() == ErrorKind::NotFound => Some((b"deleted\0".to_vec(), false)),
            Err(_) => None,
            Ok(info) => {
                let parent = path.parent()?;
                if !info.file_type().is_file() || parent.canonicalize().ok().as_deref() != Some(parent) {
                    return None;
                }
                *budget -= i64::try_from(info.size()).ok()?;
                if *budget < 0 {
                    return None;
                }
                let bytes = fs::read(&path).ok()?;
                let after = fs::symlink_metadata(&path).ok()?;
                if Self::stat_key(&info) != Self::stat_key(&after) {
                    return None;
                }
                let content = Sha256::digest(&bytes);
                let mut encoded = format!("{}\0", info.mode() & 0o7777).into_bytes();
                encoded.extend_from_slice(content.as_slice());
                Some((encoded, (info.mode() & 0o111) != 0))
            }
        }
    }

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

    fn bind_git_entries(
        rules: &Path, head: &str, required_docs: &HashSet<&str>,
        digest: &mut Sha256, protected: &mut Sha256,
    ) -> Option<bool> {
        for args in [vec!["ls-tree", "-rz", head], vec!["ls-files", "--stage", "-z"]] {
            let label = [args[0].as_bytes(), b"\0"].concat();
            digest.update(&label);
            protected.update(&label);
            let (stdout, rc) = WorktreeSignature::git(rules, &args, GIT_BOUND)?;
            if rc != 0 {
                return Some(false);
            }
            for entry in String::from_utf8(stdout).ok()?.split('\0').filter(|s| !s.is_empty()) {
                let Some((metadata, name)) = entry.split_once('\t') else {
                    return Some(false);
                };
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
