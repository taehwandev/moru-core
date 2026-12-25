//! owner: RetireDeliveryGuards; allowed imports: serde_json, crate::python_text::PythonText, and parent retire_delivery_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, git or remote writers;
//! callers/tests: native/checkout-identity/src/retire_delivery_policy.rs, retire_delivery_policy_tests.rs;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_retire_delivery tests.test_agent_retire_delivery_policy_native.

use super::str_vec;
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const REMOTE_UNITS: &[&str] = &["fix", "feat", "chore", "refactor", "test", "docs"];
const LOCAL_UNITS: &[&str] = &[
    "fix", "feat", "chore", "refactor", "test", "docs", "build", "ci", "perf", "security",
    "release", "spike",
];
const INTEGRATION_BASES: &[&str] = &["refs/heads/main", "refs/heads/master", "refs/heads/trunk"];

pub(super) struct RetireDeliveryGuards;

impl RetireDeliveryGuards {
    pub(super) fn validate_target(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let branch = obj.get("branch")?.as_str()?;
        let tip = obj.get("tip")?.as_str()?;
        let delete_remote = obj.get("delete_remote")?.as_bool()?;
        let local_only = obj.get("local_only")?.as_bool()?;
        let integrate = obj.get("integrate")?.as_bool()?;
        let error = target_error(obj, branch, tip, delete_remote, local_only, integrate)?;
        Some(json!({"allowed": error.is_none(), "error": error}))
    }

    pub(super) fn forge_remote(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "forge_verify" => forge_verify(obj),
            "remote_verify" => remote_verify(obj),
            "merge_error" => merge_error(obj),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn opt_bool(obj: &Map<String, Value>, key: &str) -> Option<Option<bool>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Bool(b)) => Some(Some(*b)),
        _ => None,
    }
}

fn valid_branch_for_mode(branch: &str, delete_remote: bool) -> bool {
    let Some((owner, rest)) = branch.split_once('/') else {
        return false;
    };
    let Some((unit, task)) = rest.split_once('/') else {
        return false;
    };
    let allowed = if delete_remote {
        REMOTE_UNITS
    } else {
        LOCAL_UNITS
    };
    !owner.is_empty()
        && owner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        && !unit.is_empty()
        && unit.bytes().all(|b| b.is_ascii_lowercase())
        && allowed.contains(&unit)
        && !task.is_empty()
        && task
            .chars()
            .all(|c| PythonText::word(c) || matches!(c, '.' | '/' | '-'))
}

fn valid_tip(tip: &str) -> bool {
    matches!(tip.len(), 40 | 64) && tip.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn target_error(
    obj: &Map<String, Value>,
    branch: &str,
    tip: &str,
    delete_remote: bool,
    local_only: bool,
    integrate: bool,
) -> Option<Option<&'static str>> {
    if branch.starts_with("release/") || (delete_remote && (local_only || integrate)) {
        return Some(Some("protected branch or conflicting mode"));
    }
    if !valid_branch_for_mode(branch, delete_remote) {
        return Some(Some("expected owner/type/task branch"));
    }
    if !valid_tip(tip) {
        return Some(Some("full reviewed tip required"));
    }
    if let Some(base) = opt_str(obj, "base")? {
        if !INTEGRATION_BASES.contains(&base) {
            return Some(Some("expected integration checkout"));
        }
    }
    if opt_bool(obj, "primary_and_distinct_ok")? == Some(false) {
        return Some(Some("expected primary checkout and distinct task path"));
    }
    if opt_bool(obj, "cwd_inside_work")? == Some(true) {
        return Some(Some("run outside the task checkout"));
    }
    if opt_bool(obj, "primary_dirty")? == Some(true) && (!local_only || integrate || delete_remote)
    {
        return Some(Some("dirty integration checkout"));
    }
    if let Some(url) = opt_str(obj, "origin_url")? {
        if url.is_empty() || url.contains('\n') || url.starts_with('-') {
            return Some(Some("ambiguous origin"));
        }
    }
    Some(None)
}

fn parse_github_repo(url: &str) -> Option<&str> {
    let rest = url
        .strip_prefix("https://github.com/")
        .or_else(|| url.strip_prefix("git@github.com:"))?;
    let (owner, raw_repo) = rest.split_once('/')?;
    if raw_repo.contains('/') {
        return None;
    }
    let repo_name = if raw_repo.len() > 4 && raw_repo.ends_with(".git") {
        &raw_repo[..raw_repo.len() - 4]
    } else {
        raw_repo
    };
    let ok = |s: &str| {
        !s.is_empty()
            && s.chars()
                .all(|c| PythonText::word(c) || matches!(c, '.' | '-'))
    };
    (ok(owner) && ok(repo_name)).then_some(&rest[..owner.len() + 1 + repo_name.len()])
}

fn forge_verify(obj: &Map<String, Value>) -> Option<Value> {
    let url = obj.get("url")?.as_str()?;
    let branch = obj.get("branch")?.as_str()?;
    let target = obj.get("target")?.as_str()?;
    let tip = obj.get("tip")?.as_str()?;
    let user = opt_str(obj, "gh_user")?;
    let pulls = match obj.get("pulls") {
        None | Some(Value::Null) => None,
        Some(Value::Array(rows)) => Some(rows),
        _ => {
            return Some(
                json!({"valid": false, "repo": Value::Null, "error": "pull request does not prove integration"}),
            )
        }
    };
    let Some(repo) = parse_github_repo(url) else {
        return Some(
            json!({"valid": false, "repo": Value::Null, "error": "cannot verify origin owner and pull requests"}),
        );
    };
    if let Some(login) = user {
        let owner = branch.split('/').next().unwrap_or("");
        if login != owner {
            return Some(json!({"valid": false, "repo": repo, "error": "branch owner mismatch"}));
        }
    }
    if let Some(rows) = pulls {
        if rows.len() >= 100 {
            return Some(
                json!({"valid": false, "repo": repo, "error": "pull request does not prove integration"}),
            );
        }
        for row in rows {
            let Some(m) = row.as_object() else {
                return Some(
                    json!({"valid": false, "repo": repo, "error": "pull request does not prove integration"}),
                );
            };
            let merged = m
                .get("merged_at")
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty());
            let base_ref = m
                .get("base")
                .and_then(Value::as_object)
                .and_then(|b| b.get("ref"))
                .and_then(Value::as_str);
            let head_sha = m
                .get("head")
                .and_then(Value::as_object)
                .and_then(|h| h.get("sha"))
                .and_then(Value::as_str);
            if !merged || base_ref != Some(target) || head_sha != Some(tip) {
                return Some(
                    json!({"valid": false, "repo": repo, "error": "pull request does not prove integration"}),
                );
            }
        }
    }
    Some(json!({"valid": true, "repo": repo, "error": Value::Null}))
}

fn remote_verify(obj: &Map<String, Value>) -> Option<Value> {
    let lines = str_vec(obj.get("lines")?)?;
    let ref_name = obj.get("ref_name")?.as_str()?;
    let base = obj.get("base")?.as_str()?;
    let tip = opt_str(obj, "tip")?;
    let expected_symref = format!("ref: {base}\tHEAD");
    if !lines.iter().any(|line| *line == expected_symref) {
        return Some(json!({
            "valid": false, "base_sha": Value::Null, "remote_ref_sha": Value::Null,
            "error": "target is not the verified default branch",
        }));
    }
    let (mut base_sha, mut remote_ref_sha) = (None, None);
    for line in lines {
        let Some((sha, name)) = line.split_once('\t') else {
            return None;
        };
        if name.contains('\t') {
            return None;
        }
        if name == base {
            base_sha = Some(sha);
        }
        if name == ref_name {
            remote_ref_sha = Some(sha);
        }
    }
    if let (Some(expected_tip), Some(seen_ref)) = (tip, remote_ref_sha) {
        if seen_ref != expected_tip {
            return Some(json!({
                "valid": false, "base_sha": base_sha, "remote_ref_sha": remote_ref_sha,
                "error": "remote branch moved",
            }));
        }
    }
    Some(json!({
        "valid": true, "base_sha": base_sha, "remote_ref_sha": remote_ref_sha, "error": Value::Null,
    }))
}

fn has_index_lock_error(lower: &str) -> bool {
    const PREFIX: &str = "unable to create '";
    for line in lower.split('\n') {
        let mut cursor = line;
        while let Some(pos) = cursor.find(PREFIX) {
            let after = &cursor[pos + PREFIX.len()..];
            if after.starts_with(".git/index.lock'") || after.contains("/.git/index.lock'") {
                return true;
            }
            cursor = after;
        }
    }
    false
}

fn merge_error(obj: &Map<String, Value>) -> Option<Value> {
    let cmd0 = obj.get("cmd0")?.as_str()?;
    let cmd1 = obj.get("cmd1")?.as_str()?;
    let merging = obj.get("merging")?.as_bool()?;
    let stderr = obj.get("stderr")?.as_str()?;
    let message = if merging {
        let lower = stderr.to_ascii_lowercase();
        if has_index_lock_error(&lower) {
            "git merge could not acquire .git/index.lock. Check active Git operations and the integration branch tip before retrying. Leave the lock in place.".to_string()
        } else if lower.contains("not possible to fast-forward") {
            "git merge cannot fast-forward. Check for concurrent changes on the integration branch and review the task against the new base.".to_string()
        } else {
            format!("{cmd0} {cmd1} failed, inspect current state before retry")
        }
    } else {
        format!("{cmd0} {cmd1} failed, inspect current state before retry")
    };
    Some(json!({"message": message}))
}
