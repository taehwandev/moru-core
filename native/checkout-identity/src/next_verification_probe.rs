//! Owner: bounded test-target discovery from a caller's changed-path list.
//! Allowed: the existing verification engine, local metadata and JSON.
//! Forbidden: Git invocation, execution of advice and workspace writes.
//! Callers/tests: agent_next_verification and its selector/omission fixtures.

use super::Verification;
use crate::callback_state::LocalState;
use serde_json::Value;
use std::path::Path;

const PATH_LIMIT: usize = 512;
const STATUS_BYTES: usize = 65_536;

fn valid_relative(raw: &str) -> bool {
    raw.len() <= 4096
        && !raw.chars().any(char::is_control)
        && !raw.split('/').any(|part| matches!(part, "" | "." | ".."))
}

fn mixed_inventory(status: &str, candidates: &[Value]) -> Option<Vec<String>> {
    if status.len() > STATUS_BYTES || candidates.is_empty() || candidates.len() > PATH_LIMIT {
        return None;
    }
    // Non-Python entries stay in the result and undergo the same lexical
    // checks. Only the exact Python subsequence may reach metadata discovery.
    let inventory = super::changed_paths(status);
    let mut projected = candidates.iter();
    for path in &inventory {
        if !valid_relative(path)
            || (path.ends_with(".py") && projected.next()?.as_str()? != path.as_str())
        {
            return None;
        }
    }
    (inventory.len() > PATH_LIMIT && projected.next().is_none()).then_some(inventory)
}

pub(crate) fn targets(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    let parsed;
    let mut inventory = None;
    let paths = match (
        payload.get("paths"),
        payload.get("porcelain"),
        payload.get("mixed_status"),
    ) {
        (Some(values), None, None) => values.as_array()?,
        (None, Some(Value::String(status)), None) if status.len() <= STATUS_BYTES => {
            parsed = super::changed_paths(status)
                .into_iter()
                .map(Value::String)
                .collect::<Vec<_>>();
            &parsed
        }
        (None, None, Some(mixed)) => {
            let values = mixed.get("python_paths")?.as_array()?;
            inventory = Some(mixed_inventory(mixed.get("porcelain")?.as_str()?, values)?);
            values
        }
        _ => return None,
    };
    if !project.is_absolute()
        || project.canonicalize().ok()?.as_path() != project
        || paths.is_empty()
        || paths.len() > PATH_LIMIT
    {
        return None;
    }
    LocalState::safe_path(project, &project.join("tests"))?;
    let paths = paths
        .iter()
        .map(|value| {
            let raw = value.as_str()?;
            if !valid_relative(raw) {
                return None;
            }
            if raw.ends_with(".py") {
                LocalState::safe_path(project, &project.join(raw))?;
            }
            Some(raw.to_owned())
        })
        .collect::<Option<Vec<_>>>()?;
    let collected = Verification::collect_targets(project, &paths)?;
    let paths = inventory.unwrap_or(paths);
    let verification = Verification::from_collected(project, paths, collected)?;
    serde_json::from_str(&verification.json()).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn exact_candidate_and_status_limits_are_inclusive() {
        let mut status = String::from(" M notes.md\n");
        let mut candidates = Vec::new();
        for i in 0..PATH_LIMIT {
            let name = format!("test_{i:03}.py");
            status.push_str(&format!("?? {name}\n"));
            candidates.push(Value::String(name));
        }
        status.push_str(&"\n".repeat(STATUS_BYTES - status.len()));
        assert_eq!(
            mixed_inventory(&status, &candidates).unwrap().len(),
            PATH_LIMIT + 1
        );
        status.push('\n');
        assert!(mixed_inventory(&status, &candidates).is_none());
    }

    #[test]
    fn mixed_status_requires_complete_ordered_targets_and_safe_inventory() {
        let mut status = String::new();
        for i in 0..PATH_LIMIT {
            status.push_str(&format!(" M docs/{i}.md\n"));
        }
        status.push_str("R  old.py -> a.py\n?? b.py\n M a.py\n?? .moru/local.py\n");
        let selected = [json!("a.py"), json!("b.py")];
        let full = mixed_inventory(&status, &selected).unwrap();
        assert_eq!(full.len(), PATH_LIMIT + 2);
        assert_eq!(&full[..2], &["a.py", "b.py"]);
        for invalid in [
            vec![],
            vec![json!("a.py")],
            vec![json!("b.py"), json!("a.py")],
            vec![json!("a.py"), json!("b.py"), json!("old.py")],
            vec![json!("a.py"); PATH_LIMIT + 1],
        ] {
            assert!(mixed_inventory(&status, &invalid).is_none());
        }
        for extra in ["?? ../outside.md\n", " M d//x.txt\n", " M c.py\n"] {
            assert!(mixed_inventory(&format!("{status}{extra}"), &selected).is_none());
        }
        status.push_str(&"한".repeat(STATUS_BYTES / 3));
        assert!(mixed_inventory(&status, &selected).is_none());
    }
}
