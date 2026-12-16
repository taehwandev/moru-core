//! owner: clean review subject eligibility, pathspec containment checks, and review refusal details.
//! allowed imports: serde_json and read-only standard filesystem canonicalization/reads.
//! forbidden imports: git mutations, lifecycle writes, approval bypasses, and command execution.
//! callers/tests: agent_review_subjects, test_agent_review_empty_scope_hint.
//! verification: exact read-only/restored/task-setup/hygiene eligibility and path containment refusals.

use serde_json::{json, Map, Value};
use std::{
    collections::HashSet,
    fs,
    path::{Component, Path},
};

const REPO_HYGIENE_CONCERNS: &[&str] = &["branch", "state", "worktree"];
const WRITING_EFFECTS: &[&str] = &["local_write", "git_write", "external_write", "destructive"];

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "read_only_pathspec" => Some(json!({"allowed": check_read_only_pathspec(obj)?})),
        "restored_pathspec" => Some(json!({"allowed": check_restored_pathspec(obj)?})),
        "task_setup_pathspec" => Some(json!({"allowed": check_task_setup_pathspec(obj)?})),
        "repo_hygiene" => Some(json!({"allowed": check_repo_hygiene(obj)?})),
        "explicit_existing_paths" => Some(json!({
            "allowed": explicit_existing_paths(obj.get("project")?.as_str()?, &string_list(obj.get("review_paths")?)?)
        })),
        "refusal_details" => refusal_details(obj),
        _ => None,
    }
}

fn check_read_only_pathspec(obj: &Map<String, Value>) -> Option<bool> {
    let Some((project, review_paths, evidence)) = load_pathspec_evidence(obj)? else {
        return Some(false);
    };
    let read_only = evidence
        .get("execution_mode")
        .and_then(|v| v.get("read_only"))
        .is_some_and(py_truthy);
    Some(read_only && explicit_existing_paths(project, &review_paths))
}

fn check_restored_pathspec(obj: &Map<String, Value>) -> Option<bool> {
    let Some((project, review_paths, evidence)) = load_pathspec_evidence(obj)? else {
        return Some(false);
    };
    let route = evidence.get("route").and_then(Value::as_object);
    let read_only = evidence
        .get("execution_mode")
        .and_then(|v| v.get("read_only"))
        .is_some_and(py_truthy);
    if !effective_effect(route).is_some_and(|e| WRITING_EFFECTS.contains(&e)) || read_only {
        return Some(false);
    }
    let dirty_paths: HashSet<String> = route
        .and_then(|r| r.get("surface_candidates"))
        .and_then(Value::as_object)
        .and_then(|s| s.get("dirty_paths"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(py_posix)
        .collect();
    let subset = review_paths
        .iter()
        .all(|p| dirty_paths.contains(&py_posix(p)));
    Some(subset && explicit_existing_paths(project, &review_paths))
}

fn check_task_setup_pathspec(obj: &Map<String, Value>) -> Option<bool> {
    let Some((project, review_paths, evidence)) = load_pathspec_evidence(obj)? else {
        return Some(false);
    };
    let route = evidence.get("route").and_then(Value::as_object);
    let cmd = route.and_then(|r| r.get("command")).and_then(Value::as_str);
    let effect = effective_effect(route);
    if cmd != Some("task") || !matches!(effect, Some("git_write" | "external_write")) {
        return Some(false);
    }
    let has_task_skill = review_paths
        .iter()
        .any(|p| py_posix(p).ends_with("/task/SKILL.md"));
    Some(has_task_skill && explicit_existing_paths(project, &review_paths))
}

fn check_repo_hygiene(obj: &Map<String, Value>) -> Option<bool> {
    let subject_kind = obj.get("review_subject_kind")?.as_str()?;
    let review_scope = obj.get("review_scope")?.as_str()?;
    let review_paths = string_list(obj.get("review_paths")?)?;
    let Some(evidence_path) = obj
        .get("evidence")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    else {
        return Some(false);
    };
    if subject_kind != "working-tree" || review_scope != "repo-hygiene" || !review_paths.is_empty()
    {
        return Some(false);
    }
    let Some(evidence) = read_json_object(evidence_path) else {
        return Some(false);
    };
    let route = evidence.get("route").and_then(Value::as_object);
    let read_only = evidence
        .get("execution_mode")
        .and_then(|v| v.get("read_only"))
        .is_some_and(py_truthy);
    let has_concern = route
        .and_then(|r| r.get("concerns"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .any(|c| REPO_HYGIENE_CONCERNS.contains(&c));
    Some(effective_effect(route) == Some("destructive") && has_concern && !read_only)
}

fn load_pathspec_evidence<'a>(
    obj: &'a Map<String, Value>,
) -> Option<Option<(&'a str, Vec<&'a str>, Value)>> {
    let subject_kind = obj.get("review_subject_kind")?.as_str()?;
    let review_scope = obj.get("review_scope")?.as_str()?;
    let review_paths = string_list(obj.get("review_paths")?)?;
    let project = obj.get("project")?.as_str()?;
    let Some(evidence_path) = obj
        .get("evidence")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
    else {
        return Some(None);
    };
    if subject_kind == "commit-range" || review_scope != "pathspec" || review_paths.is_empty() {
        return Some(None);
    }
    let Some(evidence) = read_json_object(evidence_path) else {
        return Some(None);
    };
    Some(Some((project, review_paths, evidence)))
}

fn explicit_existing_paths(project: &str, review_paths: &[&str]) -> bool {
    let Ok(project_root) = fs::canonicalize(project) else {
        return false;
    };
    review_paths.iter().all(|raw| {
        !raw.contains('*')
            && !raw.contains('?')
            && !raw.contains('[')
            && fs::canonicalize(project_root.join(raw))
                .is_ok_and(|candidate| candidate.starts_with(&project_root))
    })
}

fn refusal_details(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("kind")?.as_str()? {
        "invalid_subject" => {
            let failure = obj.get("failure")?.as_str()?;
            let mut details = vec![
                format!("review subject: {failure}"),
                String::from("invocation request: provide an ordered, non-empty commit range whose base and head both resolve to commits in the target repository"),
            ];
            if failure.contains("must be an ancestor of head") {
                details.push(String::from("invocation request: the base is not behind head, usually because the base branch moved after this branch was cut; pass the fork point instead, for example --review-base \"$(git merge-base <base> HEAD)\" (or HEAD~<n> for the last n commits)"));
            }
            details.push(String::from("review did not start, so no lifecycle checkpoint failed and repair-verify is not required"));
            Some(json!({"details": details}))
        }
        "settled_run" => {
            let state = obj.get("state")?.as_str()?;
            Some(json!({
                "details": [
                    format!("review lifecycle: bound run is already {state}; its gate ledger remains immutable"),
                    "invocation request: carry the same bounded objective and approvals into a fresh start/preflight binding, then rerun review against the current worktree",
                    "review did not start, so the terminal run has no failed checkpoint to repair; do not run repair-verify or try to revive the settled run",
                ]
            }))
        }
        "empty_scope" => {
            let failure = obj.get("failure")?.as_str()?;
            let review_scope = obj.get("review_scope")?.as_str()?;
            let suggested_range = obj
                .get("suggested_range")
                .and_then(Value::as_str)
                .unwrap_or("");
            let mut details = vec![
                format!("review scope: {review_scope}"),
                format!("review scope guard: {failure}"),
                String::from("invocation request: run the review hook before commit in the worktree that owns the changed paths; for an existing commit, complete the commit-review workflow and invoke this hook with --review-scope commit-range, --review-base, and --review-head"),
                format!("no-diff cleanup: a branch, worktree, stash or other project-state cleanup that leaves nothing to review belongs to `start --command cleanup`, which records cleanup gates and needs no review; a route that still requires review accepts it only from a run started with --approved-effect destructive and --concern {}, with this hook rerun with --review-scope repo-hygiene", REPO_HYGIENE_CONCERNS.join(" or ")),
            ];
            if !suggested_range.is_empty() {
                details.push(format!(
                    "committed branch, rerun the same review with {suggested_range}"
                ));
            }
            details.push(String::from("review did not start, so no lifecycle checkpoint failed and repair-verify is not required"));
            Some(json!({"details": details}))
        }
        "unavailable_structure" => {
            let reason = obj.get("reason")?.as_str()?;
            Some(json!({
                "structure": {
                    "checked_paths": [], "checked_path_count": 0,
                    "scope": "exact commit snapshot was unavailable",
                    "warnings": [], "failures": [reason],
                    "boundary_note_requirements": [], "net_deletion_limit": 0,
                    "net_deletions": [], "discovery": {"path_metadata": {}},
                }
            }))
        }
        _ => None,
    }
}

fn read_json_object(path: &str) -> Option<Value> {
    let value: Value = serde_json::from_str(&fs::read_to_string(path).ok()?).ok()?;
    value.is_object().then_some(value)
}

fn effective_effect(route: Option<&Map<String, Value>>) -> Option<&str> {
    route?
        .get("request_classification")?
        .get("intent_envelope")?
        .get("effective_effect")?
        .as_str()
}

fn string_list(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn py_posix(path: &str) -> String {
    let (mut parts, mut rooted) = (Vec::new(), false);
    for comp in Path::new(path).components() {
        match comp {
            Component::RootDir => rooted = true,
            Component::CurDir => {}
            Component::ParentDir => parts.push(".."),
            Component::Normal(s) => parts.push(s.to_str().unwrap_or("")),
            Component::Prefix(_) => {}
        }
    }
    if rooted {
        format!("/{}", parts.join("/"))
    } else if parts.is_empty() {
        String::from(".")
    } else {
        parts.join("/")
    }
}

fn py_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_globs_and_escaping_paths_and_formats_empty_scope() {
        let dir = std::env::temp_dir().join(format!("moru-subj-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let _ = fs::write(dir.join("doc.md"), "ok\n");
        let dir_s = dir.to_string_lossy().into_owned();
        assert!(explicit_existing_paths(&dir_s, &["doc.md"]));
        assert!(!explicit_existing_paths(&dir_s, &["*.md"]));
        assert!(!explicit_existing_paths(&dir_s, &["../outside.md"]));
        let _ = fs::remove_dir_all(&dir);
        let refusal = evaluate(&json!({
            "mode": "refusal_details", "kind": "empty_scope",
            "failure": "no changed paths", "review_scope": "working-tree",
            "suggested_range": "--review-scope commit-range --review-base main --review-head HEAD"
        }))
        .expect("refusal");
        let lines = refusal["details"].as_array().unwrap();
        assert!(lines
            .iter()
            .any(|l| l.as_str().unwrap().contains("branch or state or worktree")));
    }
}
