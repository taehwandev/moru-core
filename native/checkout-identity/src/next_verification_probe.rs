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

fn framework_inventory(status: &str) -> Option<Vec<String>> {
    if status.is_empty() || status.len() > STATUS_BYTES {
        return None;
    }
    // Use the rename destinations and exclusions of ordinary discovery.
    // No path in this representation can become a filesystem candidate.
    let inventory = super::changed_paths(status);
    if inventory.len() <= PATH_LIMIT
        || inventory
            .iter()
            .any(|path| !valid_relative(path) || path.ends_with(".py"))
    {
        return None;
    }
    Some(inventory)
}

pub(crate) fn targets(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    if let Some(status) = payload.get("framework_status") {
        if payload.as_object()?.len() != 2
            || !project.is_absolute()
            || project.canonicalize().ok()?.as_path() != project
        {
            return None;
        }
        let paths = framework_inventory(status.as_str()?)?;
        LocalState::safe_path(project, &project.join("tests"))?;
        let advice = Verification::from_collected(project, paths, Default::default())?;
        return serde_json::from_str(&advice.json()).ok();
    }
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
    discovery_reply(project, verification, payload.get("active"))
}

fn discovery_reply(
    project: &Path,
    mut verification: Verification,
    active: Option<&Value>,
) -> Option<Value> {
    // The caller checks discovery independently, including its original unittest
    // commands. Larger selections still require live receipt reconciliation.
    let mut reply: Value = serde_json::from_str(&verification.json()).ok()?;
    if let Some(context) = active {
        if context.as_object()?.len() != 3 {
            return None;
        }
        let launcher = context.get("launcher")?.as_str()?;
        let rules = context.get("rules")?.as_str()?;
        let evidence = context.get("evidence_path")?.as_str()?;
        if !verification.next_batch.is_empty() && verification.remaining_selectors.is_empty() {
            let command =
                verification.apply_active_verify(launcher, project.to_str()?, rules, evidence)?;
            reply["advice"] = serde_json::json!({
                "verify_command":command,
                "suggested_commands":verification.commands,
                "batch_status":verification.batch_status,
            });
        }
    }
    Some(reply)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn active_advice_only_for_a_single_nonempty_batch() {
        let context = json!({"launcher":"local hook","rules":"/rules","evidence_path":"a b"});
        let root = Path::new("/project");
        let test_command = "PYTHONPATH=tests:scripts python3 -B -m unittest tests.test_a";
        for count in [0, 1, 64, 65] {
            let selectors: Vec<_> = (0..count).map(|i| format!("test_{i}")).collect();
            let verification = Verification {
                next_batch: selectors.iter().take(64).cloned().collect(),
                remaining_selectors: selectors.iter().skip(64).cloned().collect(),
                selectors,
                commands: vec!["compile".into(), test_command.into()],
                ..Default::default()
            };
            let plain = discovery_reply(root, verification.clone(), None).unwrap();
            let mut active = discovery_reply(root, verification, Some(&context)).unwrap();
            let advice = active.as_object_mut().unwrap().remove("advice");
            assert_eq!(plain, active);
            assert_eq!(advice.is_some(), matches!(count, 1 | 64));
            if let Some(advice) = advice {
                let command = advice["verify_command"].as_str().unwrap();
                assert!(command.starts_with(
                    "'local hook' verify --project /project --rules /rules --evidence 'a b' "
                ));
                assert_eq!(command.matches("--test-selector ").count(), count);
                assert_eq!(advice["suggested_commands"], json!(["compile", command]));
                assert_eq!(advice["batch_status"], Value::Null);
            }
        }
        assert!(discovery_reply(root, Verification::default(), Some(&json!({}))).is_none());
    }

    #[test]
    fn framework_status_proves_no_python_candidates_after_rename_and_filtering() {
        let mut status = String::new();
        for i in (0..PATH_LIMIT).rev() {
            status.push_str(&format!(" M docs/{i:04}.md\n"));
        }
        assert!(framework_inventory(&status).is_none());
        status.push_str("R  before.py -> after.md\n?? .moru/temp.py\n M docs/0000.md\n");
        let paths = framework_inventory(&status).unwrap();
        assert_eq!(paths.len(), PATH_LIMIT + 1);
        assert_eq!(paths[0], "after.md");
        for extra in [
            "?? a.py\n",
            "R  old.md -> test_a.py\n",
            " M ../bad.md\n",
            "?? a//b\n",
        ] {
            assert!(framework_inventory(&format!("{status}{extra}")).is_none());
        }
        let mixed = json!({"project":"/","paths":[],"framework_status":status});
        assert!(targets(&mixed).is_none());
        status.push_str(&"\n".repeat(STATUS_BYTES - status.len()));
        assert_eq!(framework_inventory(&status), Some(paths));
        status.push('한');
        assert!(framework_inventory(&status).is_none());
    }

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
