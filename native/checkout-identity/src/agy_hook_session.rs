//! owner: quiet AGY input and existing process mark;
//! allowed imports: callback state, transcript, locked prompt history, edit delivery, identity, SHA-256 and std;
//! forbidden imports: guidance delivery, process creation, marker creation or cleanup;
//! callers/tests: agy_hook_process, test_native_adapter_callbacks, test_native_agy_invocation;
//! verification: exact input epoch, registry replay and existing process mark refresh.
use crate::{
    callback_state::{LocalLock, LocalState},
    doc_transcript::DocTranscript,
    python_json::Value,
    python_text::PythonText,
    runtime_identity::RuntimeIdentity,
    stop_state::StopState,
};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

pub(super) fn complete(
    payload: &Value,
    invocation: bool,
    admit: impl FnOnce() -> bool,
) -> Option<()> {
    let sid = match payload.get("conversationId") {
        None if !invocation => return admit().then_some(()),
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
    complete_in(payload, invocation, admit, &state, sid, transcript, || {
        RuntimeIdentity::hook_process("antigravity")
    })
}

fn complete_in(
    payload: &Value,
    invocation: bool,
    admit: impl FnOnce() -> bool,
    state: &Path,
    sid: &str,
    transcript: &Path,
    process: impl FnOnce() -> Option<Option<String>>,
) -> Option<()> {
    let delivery = if invocation {
        if !state.join(format!("{sid}.input.digest")).is_file() {
            return None;
        }
        repeated_input(payload, sid, transcript, state, admit)?
    } else {
        admit().then_some(())?;
        None
    };
    // Finish every fallible admission check before either observable effect.
    let mark = if transcript.iter().any(|part| part == sid) {
        match process()? {
            Some(id) => Some(existing_mark(state, &id, sid)?),
            None => None,
        }
    } else {
        None
    };
    if let Some((_locks, dir)) = delivery {
        let input = serde_json::json!({"transcript_path": transcript.to_str()?});
        crate::pretool_process::settled_delivery(&dir, &input, false)?;
    }
    if let Some(file) = mark {
        // Python treats touch failures as best effort. Never replay after publication.
        let now = SystemTime::now();
        let _ = file.set_times(fs::FileTimes::new().set_accessed(now).set_modified(now));
    }
    Some(())
}

type Delivery = Option<(Vec<LocalLock>, PathBuf)>;

fn harness_seen(state: &Path, sid: &str) -> Option<()> {
    let value = |key| env::var_os(key).unwrap_or_default().into_string().ok();
    if value("MORU_CLI_LAUNCHED")?.trim_matches(PythonText::whitespace) == "1"
        && value("MORU_HARNESS_MODE")?.trim_matches(PythonText::whitespace) == "injected"
    {
        let text = value("MORU_AGY_HARNESS_PROMPT")?;
        let text = text.trim_matches(PythonText::whitespace);
        if !text.is_empty() {
            let expected = format!("{:x}", Sha256::digest(text.as_bytes()));
            let seen =
                LocalState::read(&state.join(format!("{sid}.runtime_harness.digest")), 4096)?;
            seen.lines().any(|line| line == expected).then_some(())?;
        }
    }
    Some(())
}

fn repeated_input(
    payload: &Value,
    sid: &str,
    transcript: &Path,
    state: &Path,
    admit: impl FnOnce() -> bool,
) -> Option<Delivery> {
    let prompt = payload.get("lastUserInput")?.as_str()?;
    if prompt.trim_matches(PythonText::whitespace).is_empty() {
        return None;
    }
    let workspaces = match payload.get("workspacePaths") {
        Some(paths) => paths.as_array()?.as_slice(),
        None => &[],
    };
    // Reject unsupported histories before hashing sources. This first look
    // can never admit a callback: repeat it after both expensive checks.
    if workspaces.len() > 16 {
        return None;
    }
    check_workspaces(workspaces, sid)?;
    admit().then_some(())?;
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
    if !seen.lines().any(|line| line == expected) {
        return None;
    }
    harness_seen(state, sid)?;
    check_workspaces(workspaces, sid)
}

fn check_workspaces(workspaces: &[Value], sid: &str) -> Option<Delivery> {
    for workspace in workspaces {
        let path = workspace.as_str()?;
        if path.contains(['\r', '\n', '\0']) || path.contains("***") {
            return None;
        }
        let root = Path::new(path);
        if no_required_docs(root, sid).is_none() {
            if workspaces.len() != 1
                || env::var_os("MORU_SUB_RUN_EVIDENCE").is_some()
                || env::var_os("MORU_WORKER_EVIDENCE").is_some()
                || root.canonicalize().ok()?.as_os_str() != root.as_os_str()
                || DocTranscript::nearest_registry_project(root)?
                    .as_array()?
                    .first()?
                    .as_str()?
                    != path
                || crate::workflow_core_profile::WorkflowCoreProfile::is_core_profile(
                    None,
                    Some(root),
                )
            {
                return None;
            }
            return Some(Some(StopState::agy_delivery(root, sid)?));
        }
    }
    Some(None)
}

fn no_required_docs(path: &Path, sid: &str) -> Option<()> {
    let projects = DocTranscript::nearest_registry_project(path)?;
    if let Some(first) = projects.as_array()?.first() {
        let root = Path::new(first.as_str()?);
        let state = root.join(".moru");
        if env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() || root.canonicalize().ok()? != root {
            return None;
        }
        LocalState::safe_path(root, &state)?;
        {
            let _project = LocalState::lock(&state.join(".state.lock.lock"))?;
            let _registry = LocalState::lock(&state.join(".run-registry.json.lock"))?;
            if StopState::candidate(root, None, false).is_some() {
                return Some(());
            }
        }
        // Like the prompt reader, prove that every possible owner is a
        // different session. It takes its own fresh pair of locks and
        // validates the evidence keys, paths and generations under them.
        // An empty checkout without locks is not a proof for AGY.
        if env::var_os("MORU_WORKER_EVIDENCE").is_some()
            || StopState::prompt_history(root, sid, false)?.is_empty()
        {
            return None;
        }
    }
    Some(())
}

fn existing_mark(state: &Path, id: &str, sid: &str) -> Option<fs::File> {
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
    // release_process_session removes the mark but leaves its process directory.
    // Bound those scans separately so retired processes don't exhaust the mark
    // budget. Every live mark still has to pass Python's seven-day expiry check.
    let mut marks_left = 256usize;
    let mut oldest = meta.modified().ok()?;
    for (index, entry) in fs::read_dir(processes).ok()?.enumerate() {
        let dir = entry.ok()?;
        if index >= 4096 || !dir.file_type().ok()?.is_dir() {
            return None;
        }
        for item in fs::read_dir(dir.path()).ok()? {
            marks_left = marks_left.checked_sub(1)?;
            let info = item.ok()?.metadata().ok()?;
            if !info.is_file() {
                return None;
            }
            oldest = oldest.min(info.modified().ok()?);
        }
    }
    // Check at the end of the scan and leave near-expiry cleanup to Python.
    let now = SystemTime::now();
    if oldest < now - Duration::from_secs(7 * 86400 - 60) {
        return None;
    }
    let current = fs::symlink_metadata(mark).ok()?;
    (current.dev() == meta.dev() && current.ino() == meta.ino()).then_some(file)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_reject_before_source_validation_and_check_again_afterwards() {
        let root = env::temp_dir().join(format!("agy-prompt-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        let state = root.join(".moru");
        fs::create_dir(&state).unwrap();
        for name in [".state.lock.lock", ".run-registry.json.lock"] {
            fs::File::create(state.join(name)).unwrap();
        }
        let registry = state.join("run-registry.json");
        let active = r#"{"schema_version":1,"runs":[{"state":"running"}]}"#;
        let quiet = r#"{"schema_version":1,"runs":[]}"#;
        let payload = serde_json::json!({"lastUserInput":"step","workspacePaths":[root]});
        let payload = crate::python_json::PythonJson::parse(&payload.to_string()).unwrap();
        let digest = Sha256::digest(format!("{}\0{}\0step", root.display(), 0));
        fs::write(state.join("sid.input.digest"), format!("{digest:x}")).unwrap();
        let check = |admit: &dyn Fn() -> bool| {
            repeated_input(&payload, "sid", Path::new(""), &state, admit).map(|_| ())
        };
        fs::write(&registry, active).unwrap();
        assert_eq!(check(&|| panic!("hashed sources for active work")), None);
        fs::write(&registry, quiet).unwrap();
        assert_eq!(check(&|| false), None);
        assert_eq!(check(&|| true), Some(()));
        assert_eq!(
            check(&|| {
                fs::write(&registry, active).unwrap();
                true
            }),
            None
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn marks_are_checked_after_admission_in_the_current_process() {
        let state = env::temp_dir().join(format!("agy-during-{}", std::process::id()));
        let dir = state.join("process/current");
        fs::create_dir_all(&dir).unwrap();
        let payload = crate::python_json::PythonJson::parse("{}").unwrap();
        let check = |change: &dyn Fn()| {
            complete_in(
                &payload,
                false,
                || {
                    change();
                    true
                },
                &state,
                "sid",
                Path::new("/sid/steps.jsonl"),
                || Some(Some("current".into())),
            )
        };
        let mark = dir.join("sid");
        let other = dir.join("other");
        let old = SystemTime::now() - Duration::from_secs(3600);
        assert_eq!(
            check(&|| {
                fs::File::create(&mark).unwrap().set_modified(old).unwrap();
                fs::File::create(&other).unwrap();
            }),
            Some(())
        );
        let touched = fs::metadata(&mark).unwrap().modified().unwrap();
        assert!(touched > old);
        assert_eq!(
            check(&|| {
                let expired = old - Duration::from_secs(7 * 86400);
                fs::File::open(&other)
                    .unwrap()
                    .set_modified(expired)
                    .unwrap();
            }),
            None
        );
        assert_eq!(fs::metadata(&mark).unwrap().modified().unwrap(), touched);
        assert!(other.exists());
        fs::remove_dir_all(state).unwrap();
    }

    #[test]
    fn retired_processes_do_not_hide_live_or_expired_marks() {
        let state = env::temp_dir().join(format!("agy-marks-{}", std::process::id()));
        fs::create_dir(&state).unwrap();
        let processes = state.join("process");
        let active = processes.join("active");
        fs::create_dir_all(&active).unwrap();
        for i in 0..400 {
            fs::create_dir(processes.join(i.to_string())).unwrap();
        }
        let mark = active.join("sid");
        let earlier = SystemTime::now() - Duration::from_secs(3600);
        fs::File::create(&mark)
            .unwrap()
            .set_modified(earlier)
            .unwrap();
        let before = fs::metadata(&mark).unwrap().modified().unwrap();
        existing_mark(&state, "active", "sid")
            .unwrap()
            .set_modified(SystemTime::now())
            .unwrap();
        let refreshed = fs::metadata(&mark).unwrap().modified().unwrap();
        assert!(refreshed > before);

        let peer = processes.join("399/peer");
        let expired = SystemTime::now() - Duration::from_secs(8 * 86400);
        let file = fs::File::create(&peer).unwrap();
        file.set_modified(expired).unwrap();
        assert!(existing_mark(&state, "active", "sid").is_none());
        assert_eq!(fs::metadata(&mark).unwrap().modified().unwrap(), refreshed);
        assert!(peer.exists());

        file.set_modified(earlier).unwrap();
        for i in 0..255 {
            fs::File::create(active.join(i.to_string())).unwrap();
        }
        assert!(existing_mark(&state, "active", "sid").is_none());
        assert_eq!(fs::metadata(&mark).unwrap().modified().unwrap(), refreshed);
        fs::remove_dir_all(state).unwrap();
    }
}
