//! owner: Claude post-tool callbacks without a matching run;
//! allowed imports: local post observer, locked prompt and failed run history, Python JSON and std;
//! forbidden imports: checkpoint or test writers, tool execution and authorization;
//! callers/tests: claude_post_tool, test_native_claude_post;
//! verification: locked session parity, refusal before effects and failed interpreter.
#[path = "claude_post_failed.rs"]
mod failed;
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
    // Markers survive finish. A later session can be using the same checkout.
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
    if edit {
        direct_edit(payload, cwd, &root)?;
    }
    let inactive = marked && locked_marker(&root, payload)?;
    // Reject a live or uncertain binding before the source scan. Release
    // both locks for hashing, then repeat the full proof before returning.
    if (!inactive && StopState::prompt_history(&root, session, false)?.is_empty()) || !current() {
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
    if inactive {
        return locked_marker(&root, payload)?.then_some(true);
    }
    let locks = StopState::prompt_history(&root, session, false)?;
    if marked {
        if marker_history(&root.join(".moru"), payload)? {
            return None;
        }
        if edit {
            direct_edit(payload, cwd, &root)?;
        }
    }
    (!locks.is_empty()).then_some(true)
}

fn locked_marker(root: &Path, payload: &Value) -> Option<bool> {
    let state = root.join(".moru");
    LocalState::safe_path(root, &state.join(".state.lock"))?;
    let _project = LocalState::lock(&state.join(".state.lock.lock"))?;
    let _registry = LocalState::lock(&state.join(".run-registry.json.lock"))?;
    marker_history(&state, payload)
}

// True only when the edit-specific check proved every unfinished binding
// under both locks. Other markers still require the shared prompt history.
fn marker_history(state: &Path, payload: &Value) -> Option<bool> {
    let raw = LocalState::read(&state.join("run-registry.json"), 1048576)?;
    let registry: serde_json::Value = serde_json::from_str(&raw).ok()?;
    let runs = registry.get("runs")?.as_array()?;
    if runs.is_empty() || runs.len() > 512 {
        return None;
    }
    let mut terminal = false;
    let mut live = false;
    let mut failed = false;
    for row in runs {
        match row["state"].as_str()? {
            "completed" | "cancelled" => terminal = true,
            "running" => live = true,
            "failed" => failed = true,
            _ => return None,
        }
    }
    if !live && !failed {
        return Some(false);
    }
    if !matches!(payload["tool_name"].as_str()?, "Edit" | "Write") {
        return None;
    }
    LocalState::empty(&state.join("claims"))?;
    let root = state.parent()?;
    let path = Path::new(payload["tool_input"]["file_path"].as_str()?);
    let relative = path.strip_prefix(root).ok()?.to_str()?.to_ascii_lowercase();
    let sensitive = "hook settings secret credential token password private key template env sample example id_";
    if relative.split('/').any(|part| part.starts_with('.'))
        || sensitive
            .split_whitespace()
            .any(|term| relative.contains(term))
    {
        return None;
    }
    LocalState::safe_path(root, path)?;
    if failed
        && (terminal || live)
        && registry["schema_version"] == 1
        && failed::inactive(root, payload["session_id"].as_str()?, path, runs).is_some()
    {
        direct_edit(payload, root, root)?;
        return Some(true);
    }
    (terminal
        && live
        && matches!(
            path.extension()?.to_str()?,
            "rs" | "py" | "ts" | "tsx" | "js" | "jsx" | "swift" | "kt" | "go" | "md" | "txt"
        ))
    .then_some(false)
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

#[cfg(test)]
#[test]
fn marked_edit_rechecks_after_source_scan() {
    use crate::python_json::PythonJson;
    use serde_json::json;
    use sha2::{Digest, Sha256};
    use std::os::unix::fs::symlink;

    let root = std::env::temp_dir()
        .canonicalize()
        .unwrap()
        .join(format!("post-edit-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    fs::create_dir(root.join(".git")).unwrap();
    let state = root.join(".moru");
    fs::create_dir_all(state.join("claude-pretool-gate")).unwrap();
    for file in [
        ".state.lock.lock",
        ".run-registry.json.lock",
        "claude-pretool-gate/me.edited",
    ] {
        fs::write(state.join(file), "").unwrap();
    }
    let target = root.join("한글.py");
    fs::write(&target, "").unwrap();
    let payload = PythonJson::parse_with_diagnostic(
        &json!({"cwd":root,"tool_name":"Edit","tool_use_id":"edit",
                "tool_input":{"file_path":target}})
        .to_string(),
        Some(640),
        None,
    )
    .unwrap()
    .unwrap();
    let row = |letter: &str, status: &str| {
        let id = letter.repeat(32);
        let relative = format!(".moru/runs/{id}/preflight.json");
        fs::create_dir_all(root.join(&relative).parent().unwrap()).unwrap();
        json!({"state":status, "run_id":id, "resume_generation":0,
               "evidence_name":"preflight.json","evidence_key":format!("{:x}",Sha256::digest(relative))})
    };
    let register = |status| {
        let rows = json!({"schema_version":1,"runs":[row("a","completed"),row("b",status)]});
        fs::write(state.join("run-registry.json"), rows.to_string()).unwrap();
    };
    let bind = |session| {
        let data = json!({"runtime_session":{"runtime":"claude","session_id":session,"resume_generation":0}});
        fs::write(
            state
                .join("runs")
                .join("b".repeat(32))
                .join("preflight.json"),
            data.to_string(),
        )
        .unwrap();
    };
    register("running");
    bind("peer");
    assert_eq!(unbound(&payload, "me", || true), Some(true));
    assert_eq!(
        unbound(&payload, "me", || {
            bind("me");
            true
        }),
        None
    );
    bind("peer");
    assert_eq!(
        unbound(&payload, "me", || {
            register("completed");
            true
        }),
        Some(true)
    );
    register("running");
    let claims = state.join("claims");
    fs::create_dir(&claims).unwrap();
    let claim = claims.join("peer");
    assert_eq!(
        unbound(&payload, "me", || {
            fs::write(&claim, "").unwrap();
            true
        }),
        None
    );
    fs::remove_file(claim).unwrap();
    assert_eq!(
        unbound(&payload, "me", || {
            fs::remove_file(&target).unwrap();
            symlink(std::env::current_exe().unwrap(), &target).unwrap();
            true
        }),
        None
    );
    fs::remove_dir_all(root).unwrap();
}
