//! Terminal-history/legacy-marker proof. Never interprets unfinished work.
use crate::callback_state::LocalState as State;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub(crate) struct StopState;

impl StopState {
    // Advisory before the source scan; only rejects. Quiet admission rechecks
    // this exact condition under the existing project and registry locks.
    pub(crate) fn candidate(root: &Path, session: Option<&str>) -> Option<()> {
        let registry = root.join(".moru/run-registry.json");
        State::safe_path(root, &registry)?;
        if !missing(&registry)? {
            let value: Value = serde_json::from_str(&State::read(&registry, 1048576)?).ok()?;
            if value.get("schema_version")?.as_u64()? != 1 {
                return None;
            }
            let mut remaining = 1024 * 1024;
            let mut checked = 0;
            for run in value.get("runs")?.as_array()? {
                if !matches!(
                    run.get("state")?.as_str()?,
                    "completed" | "cancelled" | "failed"
                ) {
                    return None;
                }
                if let Some(session) = session {
                    if run.get("state")?.as_str()? == "completed" {
                        checked += 1;
                        if checked > 64 {
                            return None;
                        }
                        unrelated_completion(root, run, session, &mut remaining)?;
                    }
                }
            }
        }
        Some(())
    }

    // Publication and retirement are session-wide across Git checkouts.
    // Do not infer that peers are idle from the current registry.
    pub(crate) fn standalone_checkout(root: &Path) -> Option<()> {
        let git = root.join(".git");
        if State::absent_dir(&git)?
            || [
                "GIT_DIR",
                "GIT_COMMON_DIR",
                "GIT_WORK_TREE",
                "MORU_WORKER_EVIDENCE",
            ]
            .iter()
            .any(|key| env::var_os(key).is_some_and(|v| !v.is_empty()))
        {
            return None;
        }
        State::empty(&git.join("worktrees"))
    }

    pub(crate) fn quiet(
        project: &Path,
        state: &Path,
        runtime: &str,
        session: &str,
        repeated_claude_stop: bool,
    ) -> Option<()> {
        let local = project.join(".moru");
        // Prove the nearest Git root is also Claude's opt-in root.
        State::safe_path(project, &local)?;
        if State::absent_dir(&local)?
            || local.canonicalize().ok()? == state.canonicalize().ok()?
            || local.canonicalize().ok()?
                == PathBuf::from(env::var_os("HOME")?)
                    .join(".moru")
                    .canonicalize()
                    .ok()?
        {
            return None;
        }
        for marker in ["moru-root", "projects.json", "bin/moru-hook"] {
            if !missing(&local.join(marker))? {
                return None;
            }
        }
        let mut roots = vec![project.to_owned()];
        if runtime == "claude" {
            let index = state.join("claude-session-projects").join(session);
            State::safe_path(state, &index)?;
            if !missing(&index)? {
                for line in State::read(&index, 8192)?.lines() {
                    let line = crate::statusline::Renderer::strip(line);
                    if line.is_empty() {
                        continue;
                    }
                    let path = Path::new(line);
                    if !path.is_absolute() || path.canonicalize().ok()?.as_path() != path {
                        return None;
                    }
                    if !roots.iter().any(|p| p == path) {
                        roots.push(path.to_owned());
                    }
                    if roots.len() > 8 {
                        return None;
                    }
                }
            }
        }
        for root in roots {
            let local = root.join(".moru");
            State::safe_path(&root, &local)?;
            // Python creates these locks on first lookup; never skip that effect.
            let _project_lock = State::lock(&local.join(".state.lock.lock"))?;
            let _registry_lock = State::lock(&local.join(".run-registry.json.lock"))?;
            Self::standalone_checkout(&root)?;
            Self::candidate(&root, Some(session))?;
            // Claude suppresses a second legacy reminder. Still validate the
            // markers before applying this exception and check every root.
            if runtime == "claude" && !legacy_quiet(&root, session)? && !repeated_claude_stop {
                return None;
            }
        }
        Some(())
    }
}

// A completed run may still owe delivery. Only inspect canonical or legacy
// preflights under the existing locks. Python owns every matching session.
fn unrelated_completion(
    root: &Path,
    run: &Value,
    session: &str,
    remaining: &mut u64,
) -> Option<()> {
    let id = run.get("run_id")?.as_str()?;
    let name = run.get("evidence_name")?.as_str()?;
    if id.len() != 32
        || !id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        || matches!(name, "" | "." | "..")
        || name.contains('/')
    {
        return None;
    }
    let key = run.get("evidence_key")?.as_str()?;
    let relative = [format!(".moru/runs/{id}/{name}"), format!(".moru/{name}")]
        .into_iter()
        .find(|path| format!("{:x}", Sha256::digest(path.as_bytes())) == key)?;
    let path = root.join(relative);
    State::safe_path(root, &path)?;
    if missing(&path)? {
        return Some(());
    }
    if !fs::symlink_metadata(&path).ok()?.is_file() {
        return None;
    }
    let raw = State::read(&path, *remaining)?;
    *remaining -= raw.len() as u64;
    let evidence: Value = serde_json::from_str(&raw).ok()?;
    let bound = evidence
        .get("runtime_session")?
        .get("session_id")?
        .as_str()?;
    (bound != session).then_some(())
}

fn missing(path: &Path) -> Option<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Some(false),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(true),
        _ => None,
    }
}

fn timestamp(path: &Path) -> Option<Option<SystemTime>> {
    State::safe_path(path.parent()?, path)?;
    if missing(path)? {
        return Some(None);
    }
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    Some(Some(meta.modified().ok()?))
}

fn legacy_quiet(root: &Path, session: &str) -> Option<bool> {
    let directory = root.join(".moru/claude-pretool-gate");
    State::safe_path(root, &directory)?;
    let Some(edited) = timestamp(&directory.join(format!("{session}.edited")))? else {
        return Some(true);
    };
    for suffix in ["finished", "settled", "stop-blocked"] {
        if timestamp(&directory.join(format!("{session}.{suffix}")))?
            .is_some_and(|stamp| stamp >= edited)
        {
            return Some(true);
        }
    }
    Some(false) // Shared finish.json remains Python-owned compatibility.
}
