//! Owner: bounded test-target discovery from a caller's changed-path list.
//! Allowed: the existing verification engine, local metadata and JSON.
//! Forbidden: Git invocation, execution of advice and workspace writes.
//! Callers/tests: agent_next_verification and its selector/omission fixtures.

use super::Verification;
use crate::callback_state::LocalState;
use serde_json::Value;
use std::path::Path;

pub(crate) fn targets(payload: &Value) -> Option<Value> {
    let project = Path::new(payload.get("project")?.as_str()?);
    let parsed;
    let paths = match (payload.get("paths"), payload.get("porcelain")) {
        (Some(values), None) => values.as_array()?,
        (None, Some(Value::String(status))) if status.len() <= 65_536 => {
            parsed = super::changed_paths(status)
                .into_iter()
                .map(Value::String)
                .collect::<Vec<_>>();
            &parsed
        }
        _ => return None,
    };
    if !project.is_absolute()
        || project.canonicalize().ok()?.as_path() != project
        || paths.is_empty()
        || paths.len() > 512
    {
        return None;
    }
    LocalState::safe_path(project, &project.join("tests"))?;
    let paths = paths
        .iter()
        .map(|value| {
            let raw = value.as_str()?;
            if raw.len() > 4096
                || raw.chars().any(char::is_control)
                || raw.split('/').any(|part| matches!(part, "" | "." | ".."))
            {
                return None;
            }
            if raw.ends_with(".py") {
                LocalState::safe_path(project, &project.join(raw))?;
            }
            Some(raw.to_owned())
        })
        .collect::<Option<Vec<_>>>()?;
    let collected = Verification::collect_targets(project, &paths)?;
    serde_json::from_str(&Verification::from_collected(project, paths, collected)?.json()).ok()
}
