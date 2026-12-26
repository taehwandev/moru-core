//! owner: read-only review reuse snapshot capture across project, rules and checker trees.
//! allowed imports: capsule worktree Git helper, scope inputs, reuse files, std path/collections, sha2, JSON.
//! forbidden imports: filesystem writes, Git mutations, approval policy and network.
//! callers/tests: agent_review_reuse and review reuse parity fixtures.
//! verification: stage-0/partial-staging invariants, commit-range ancestry and canonical digests.
use super::{
    capsule_worktree_signature::WorktreeSignature,
    review_scope_inputs::ReviewScopeInputs,
};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashSet},
    path::{Path, PathBuf},
};

#[path = "review_reuse_files.rs"]
mod review_reuse_files;
use review_reuse_files::ReviewReuseFiles;

const GIT_BOUND: u64 = 16 * 1024 * 1024;
const ALLOWED_GIT_OPS: [&str; 5] = ["rev-parse", "rev-list", "status", "diff", "ls-files"];

enum CapErr {
    Git(String, i32),
    Fs(i32),
    Invalid(&'static str),
}

impl From<(Option<i32>, &'static str)> for CapErr {
    fn from((errno, name): (Option<i32>, &'static str)) -> Self {
        match errno {
            Some(code) => Self::Fs(code),
            None => Self::Invalid(name),
        }
    }
}

impl CapErr {
    fn to_json(&self) -> Value {
        match self {
            Self::Git(op, rc) => json!({
                "kind": "git_read_failed",
                "operation": if ALLOWED_GIT_OPS.contains(&op.as_str()) { op.as_str() } else { "local-read" },
                "returncode": rc,
            }),
            Self::Fs(code) => json!({"kind": "filesystem_read_failed", "errno": code}),
            Self::Invalid(name) => json!({"kind": "invalid_snapshot_state", "exception_type": name}),
        }
    }
}

pub(super) struct ReviewReuseSnapshot;

impl ReviewReuseSnapshot {
    pub(super) fn capture(payload: &Value) -> Option<Value> {
        let project = Self::canonical_dir(payload.get("project")?.as_str()?)?;
        let rules = Self::canonical_dir(payload.get("rules")?.as_str()?)?;
        let checker = Self::canonical_dir(payload.get("checker_dir")?.as_str()?)?;
        let subject = payload.get("subject")?.as_object()?;
        let kind = subject.get("kind")?.as_str()?;
        if kind != "working-tree" && kind != "commit-range" {
            return Some(json!({"snapshot": Value::Null}));
        }
        let scope = payload.get("scope")?.as_str()?;
        let paths: Vec<String> = payload
            .get("paths")?
            .as_array()?
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<_>>()?;
        let python = payload.get("python")?.as_str()?;
        let limits = payload.get("limits")?.as_object()?.clone();
        let memo_path = payload.get("memo_path").and_then(Value::as_str);
        match Self::run(&project, &rules, &checker, subject, kind, scope, &paths, python, limits, memo_path) {
            Ok(Some(snapshot)) => Some(json!({"snapshot": snapshot})),
            Ok(None) => Some(json!({"snapshot": Value::Null})),
            Err(err) => Some(json!({"snapshot": Value::Null, "failure": err.to_json()})),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn run(
        project: &Path, rules: &Path, checker: &Path, subject: &Map<String, Value>,
        kind: &str, scope: &str, paths: &[String], python: &str,
        limits: Map<String, Value>, memo_path: Option<&str>,
    ) -> Result<Option<Value>, CapErr> {
        let scoped = kind == "working-tree" && scope == "pathspec" && !paths.is_empty();
        let selected: Vec<&str> = if scoped { paths.iter().map(String::as_str).collect() } else { Vec::new() };
        let head = Self::git_utf8(project, &["rev-parse", "--verify", "HEAD"])?.trim().to_owned();
        let mut base_out: Option<String> = None;
        let mut names_bytes = if kind == "commit-range" {
            let base = subject.get("base_sha").and_then(Value::as_str).ok_or(CapErr::Invalid("KeyError"))?;
            let head_sha = subject.get("head_sha").and_then(Value::as_str).ok_or(CapErr::Invalid("KeyError"))?;
            if head != head_sha || !Self::git(project, &["status", "--porcelain"])?.is_empty() {
                return Ok(None);
            }
            let parents: Vec<String> = Self::git_utf8(project, &["rev-list", "--parents", "-n", "1", &head])?
                .split_whitespace().map(str::to_owned).collect();
            if parents != vec![head.clone(), base.to_owned()] {
                return Ok(None);
            }
            base_out = Some(base.to_owned());
            Self::git(project, &["diff", "--name-only", "-z", "--no-renames", base, &head, "--"])?
        } else {
            let mut args = vec!["diff", "--name-only", "-z", "--no-renames", "HEAD", "--"];
            args.extend_from_slice(&selected);
            Self::git(project, &args)?
        };
        let mut other_args = vec!["ls-files", "--others", "--exclude-standard", "-z", "--"];
        other_args.extend_from_slice(&selected);
        names_bytes.extend_from_slice(&Self::git(project, &other_args)?);
        let changed = Self::null_paths(&names_bytes)?;
        let files = ReviewReuseFiles::new(None).records(project, &changed, false)?;
        Self::verify_index(project, &selected, &files)?;
        let rules_names = Self::null_paths(&Self::git(rules, &["ls-files", "--cached", "--others", "--exclude-standard", "-z"])?)?;
        // A checker under rules is listed twice. Share hashes only inside this
        // capture. Each list still checks its own parents, metadata and limits.
        let mut inputs = ReviewReuseFiles::new(memo_path);
        let rules_files = inputs.records(rules, &rules_names, true)?;
        let checker_names = ReviewReuseFiles::collect_py_files(checker)?;
        let checker_files = inputs.records(checker, &checker_names, false)?;
        let mut snap = Map::new();
        if let Some(base) = base_out {
            snap.insert("base".into(), json!(base));
        }
        snap.insert("project".into(), json!(project.to_str().ok_or(CapErr::Invalid("ValueError"))?));
        if scoped {
            let binding = ReviewScopeInputs::binding(&json!({
                "project": project.to_str().ok_or(CapErr::Invalid("ValueError"))?,
                "paths": paths, "include_index": false,
            })).ok_or(CapErr::Invalid("ValueError"))?;
            snap.insert("scope_inputs".into(), binding.get("digest").cloned().ok_or(CapErr::Invalid("ValueError"))?);
        } else {
            let rules_head = Self::git_utf8(rules, &["rev-parse", "--verify", "HEAD"])?.trim().to_owned();
            snap.insert("head".into(), json!(head));
            snap.insert("rules_head".into(), json!(rules_head));
        }
        snap.insert("files".into(), Value::Object(files));
        snap.insert("scope".into(), json!(scope));
        snap.insert("paths".into(), json!(paths));
        snap.insert("rules".into(), json!(rules.to_str().ok_or(CapErr::Invalid("ValueError"))?));
        snap.insert("rules_sha256".into(), json!(Self::digest(&Value::Object(rules_files))));
        snap.insert("checker_sha256".into(), json!(Self::digest(&Value::Object(checker_files))));
        snap.insert("python".into(), json!(python));
        snap.insert("limits".into(), Value::Object(limits));
        Ok(Some(Value::Object(snap)))
    }

    fn verify_index(project: &Path, selected: &[&str], files: &Map<String, Value>) -> Result<(), CapErr> {
        let mut staged_args = vec!["diff", "--cached", "--name-only", "-z", "--no-renames", "HEAD", "--"];
        staged_args.extend_from_slice(selected);
        let staged: HashSet<String> = Self::null_paths(&Self::git(project, &staged_args)?)?.into_iter().collect();
        let index_text = Self::git_utf8(project, &["ls-files", "--stage", "-z"])?;
        let mut indexed: HashSet<String> = HashSet::new();
        for entry in index_text.split('\0').filter(|s| !s.is_empty()) {
            let (meta, name) = entry.split_once('\t').ok_or(CapErr::Invalid("ValueError"))?;
            indexed.insert(name.to_owned());
            let mut parts = meta.split_whitespace();
            let (mode, oid, stage) = (
                parts.next().ok_or(CapErr::Invalid("ValueError"))?,
                parts.next().ok_or(CapErr::Invalid("ValueError"))?,
                parts.next().ok_or(CapErr::Invalid("ValueError"))?,
            );
            if stage != "0" {
                return Err(CapErr::Invalid("ValueError"));
            }
            if staged.contains(name) {
                let rec = files.get(name).and_then(Value::as_object).ok_or(CapErr::Invalid("ValueError"))?;
                if rec.get("mode").and_then(Value::as_str) != Some(mode)
                    || rec.get("blob").and_then(Value::as_str) != Some(oid)
                {
                    return Err(CapErr::Invalid("ValueError"));
                }
            }
        }
        for name in staged.difference(&indexed) {
            if !name.is_empty() && !matches!(files.get(name), None | Some(Value::Null)) {
                return Err(CapErr::Invalid("ValueError"));
            }
        }
        Ok(())
    }

    fn canonical_dir(raw: &str) -> Option<PathBuf> {
        let path = Path::new(raw);
        path.is_absolute().then(|| path.canonicalize().ok()).flatten()
    }
    fn git(root: &Path, args: &[&str]) -> Result<Vec<u8>, CapErr> {
        let op = args.first().copied().unwrap_or("local-read").to_owned();
        let (out, rc) = WorktreeSignature::git(root, args, GIT_BOUND).ok_or_else(|| CapErr::Git(op.clone(), 1))?;
        if rc != 0 { return Err(CapErr::Git(op, rc)); }
        Ok(out)
    }
    fn git_utf8(root: &Path, args: &[&str]) -> Result<String, CapErr> {
        String::from_utf8(Self::git(root, args)?).map_err(|_| CapErr::Invalid("UnicodeDecodeError"))
    }
    fn null_paths(bytes: &[u8]) -> Result<Vec<String>, CapErr> {
        let text = String::from_utf8(bytes.to_vec()).map_err(|_| CapErr::Invalid("UnicodeDecodeError"))?;
        Ok(text.split('\0').filter(|s| !s.is_empty()).map(str::to_owned).collect::<BTreeSet<_>>().into_iter().collect())
    }
    pub(super) fn digest(value: &Value) -> String {
        format!("{:x}", Sha256::digest(ReviewScopeInputs::canonical_ascii(value).as_bytes()))
    }
}
