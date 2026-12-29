//! owner: Claude post-tool callbacks without a matching run;
//! allowed imports: local post observer, locked prompt history, Python JSON and std;
//! forbidden imports: checkpoint or test writers, tool execution and authorization;
//! callers/tests: claude_post_tool, test_native_claude_post;
//! verification: locked session parity, refusal before effects and failed interpreter.
use super::{bound_run, project_root};
use crate::{callback_state::LocalState, python_json::Value, stop_state::StopState};
use std::{fs, path::Path};

pub(super) fn unbound(
    payload: &Value,
    session: &str,
    current: impl FnOnce() -> bool,
) -> Option<bool> {
    let cwd = Path::new(payload.get("cwd")?.as_str()?);
    if session.len() > 128
        || !session
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        || !cwd.is_absolute()
    {
        return None;
    }
    // Markers survive finish. Reject live claims before hashing sources or
    // reading preflights, but allow settled history through the full proof.
    let marker = cwd
        .join(".moru/claude-pretool-gate")
        .join(format!("{session}.edited"));
    let marked = match fs::symlink_metadata(marker) {
        Ok(meta) if meta.is_file() => true,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
        _ => return None,
    };
    let edit = payload.get("tool_name")?.as_str()? != "Bash";
    let root = project_root(cwd)?;
    if marked {
        let state = root.join(".moru");
        LocalState::safe_path(&root, &state.join(".state.lock"))?;
        let _project = LocalState::lock(&state.join(".state.lock.lock"))?;
        let _registry = LocalState::lock(&state.join(".run-registry.json.lock"))?;
        settled(&state)?;
    }
    if edit {
        direct_edit(payload, cwd, &root)?;
    }
    // Reject a live or uncertain binding before the source scan. Release
    // both locks for hashing, then repeat the full proof before returning.
    if StopState::prompt_history(&root, session, false)?.is_empty() || !current() {
        return None;
    }
    if project_root(cwd)? != root {
        return None;
    }
    if edit {
        direct_edit(payload, cwd, &root)?;
    }
    if bound_run(&root, session)?.is_some() {
        return None;
    }
    let locks = StopState::prompt_history(&root, session, false)?;
    if marked {
        settled(&root.join(".moru"))?;
    }
    (!locks.is_empty()).then_some(true)
}

// Caller holds project then registry lock. The shared history reader still
// validates paths and keys. A marker never establishes session ownership.
fn settled(state: &Path) -> Option<()> {
    let raw = LocalState::read(&state.join("run-registry.json"), 1048576)?;
    let registry: serde_json::Value = serde_json::from_str(&raw).ok()?;
    let runs = registry.get("runs")?.as_array()?;
    (!runs.is_empty()
        && runs.len() <= 512
        && runs
            .iter()
            .all(|row| matches!(row["state"].as_str(), Some("completed" | "cancelled"))))
    .then_some(())
}

// The lexical and resolved target must both select the cwd checkout.
// Never infer ownership of a missing file, an alias or a nested checkout.
fn direct_edit(payload: &Value, cwd: &Path, root: &Path) -> Option<()> {
    let input = payload.get("tool_input")?.as_object()?;
    let path = Path::new(input.get("file_path")?.as_str()?);
    if input.contains_key("notebook_path")
        || payload.get("tool_use_id")?.as_str()?.is_empty()
        || cwd.as_os_str() != root.as_os_str()
        || !path.is_absolute()
        || path
            .strip_prefix(root)
            .ok()?
            .iter()
            .any(|v| v == ".git" || v == ".moru")
        || !path.is_file()
        || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
        || project_root(path.parent()?)? != root
    {
        return None;
    }
    Some(())
}
