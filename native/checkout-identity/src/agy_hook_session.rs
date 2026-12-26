//! owner: quiet AGY input and existing process mark;
//! allowed imports: callback state, transcript, terminal registry, identity, SHA-256 and std;
//! forbidden imports: guidance delivery, process creation, marker creation or cleanup;
//! callers/tests: agy_hook_process, test_native_adapter_callbacks;
//! verification: exact input epoch, registry replay and existing process mark refresh.
use crate::{
    callback_state::LocalState, doc_transcript::DocTranscript, python_json::Value,
    python_text::PythonText, runtime_identity::RuntimeIdentity, stop_state::StopState,
};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

pub(super) fn complete(payload: &Value, invocation: bool) -> Option<()> {
    let sid = match payload.get("conversationId") {
        None if !invocation => return Some(()),
        value => value?.as_str()?,
    };
    if sid.is_empty()
        || !sid
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return None;
    }
    let transcript = match payload.get("transcriptPath") {
        Some(value) => Path::new(value.as_str()?),
        None => Path::new(""),
    };
    let home = PathBuf::from(env::var_os("HOME")?);
    let state = home.join(".moru/agy-hook");
    LocalState::safe_path(&home, &state)?;
    if invocation {
        repeated_input(payload, sid, transcript, &state)?;
    }
    // A real hook refreshes this process's conversation even on a quiet step.
    // Perform that one effect last. A new mark or any expiry belongs to Python.
    if transcript.iter().any(|part| part == sid) {
        if let Some(id) = RuntimeIdentity::hook_process("antigravity")? {
            refresh_existing(&state, &id, sid)?;
        }
    }
    Some(())
}

fn repeated_input(payload: &Value, sid: &str, transcript: &Path, state: &Path) -> Option<()> {
    let prompt = payload.get("lastUserInput")?.as_str()?;
    if prompt.trim_matches(PythonText::whitespace).is_empty() {
        return None;
    }
    let workspaces = match payload.get("workspacePaths") {
        Some(paths) => paths.as_array()?.as_slice(),
        None => &[],
    };
    let cwd = match workspaces.first() {
        Some(first) => first.as_str()?.to_owned(),
        None => env::current_dir()
            .ok()?
            .into_os_string()
            .into_string()
            .ok()?,
    };
    let epoch = if transcript.as_os_str().is_empty() {
        0
    } else {
        // Decline checkpoints whose count depends on Python's integer limit.
        let count = DocTranscript::agy_compaction_count(transcript, 0)?;
        if count != 0 && DocTranscript::agy_compaction_count(transcript, 640)? != count {
            return None;
        }
        count
    };
    let digest = Sha256::digest(format!("{cwd}\0{epoch}\0{prompt}").as_bytes());
    let expected = format!("{digest:x}");
    let seen = LocalState::read(&state.join(format!("{sid}.input.digest")), 4096)?;
    if !seen.lines().any(|line| line == expected) || workspaces.len() > 16 {
        return None;
    }
    for workspace in workspaces {
        let path = workspace.as_str()?;
        if path.contains(['\r', '\n', '\0']) {
            return None;
        }
        no_required_docs(Path::new(path))?;
    }
    Some(())
}

fn no_required_docs(path: &Path) -> Option<()> {
    let projects = DocTranscript::nearest_registry_project(path)?;
    if let Some(first) = projects.as_array()?.first() {
        let root = Path::new(first.as_str()?);
        let state = root.join(".moru");
        if env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() || root.canonicalize().ok()? != root {
            return None;
        }
        LocalState::safe_path(root, &state)?;
        let _project = LocalState::lock(&state.join(".state.lock.lock"))?;
        let _registry = LocalState::lock(&state.join(".run-registry.json.lock"))?;
        StopState::candidate(root, None, false)?;
    }
    Some(())
}

fn refresh_existing(state: &Path, id: &str, sid: &str) -> Option<()> {
    let processes = state.join("process");
    let mark = processes.join(id).join(sid);
    LocalState::safe_path(state, &mark)?;
    let file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(&mark)
        .ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() != 0 {
        return None;
    }
    // Python prunes marks older than seven days. Defer near the boundary too.
    let cutoff = SystemTime::now() - Duration::from_secs(7 * 86400 - 60);
    let mut budget = 256usize;
    for entry in fs::read_dir(processes).ok()? {
        budget = budget.checked_sub(1)?;
        let dir = entry.ok()?;
        if !dir.file_type().ok()?.is_dir() {
            return None;
        }
        for item in fs::read_dir(dir.path()).ok()? {
            budget = budget.checked_sub(1)?;
            let info = item.ok()?.metadata().ok()?;
            if !info.is_file() || info.modified().ok()? < cutoff {
                return None;
            }
        }
    }
    let now = SystemTime::now();
    file.set_times(fs::FileTimes::new().set_accessed(now).set_modified(now))
        .ok()
}
