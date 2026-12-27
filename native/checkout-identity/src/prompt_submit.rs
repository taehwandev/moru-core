//! owner: warm UserPromptSubmit admission, answer-first notice and request recording;
//! allowed imports: std, libc, sha2, serde_json, LocalState, StopState, Renderer, workflow advisory;
//! forbidden imports: authorization, run mutation, provider and delivery APIs;
//! callers/tests: MailboxProcess, test_native_prompt_submit;
//! verification: isolated Python parity, failed interpreter and exact stdin replay.
use crate::{
    callback_state::LocalState as State, statusline::Renderer, stop_state::StopState,
    workflow_query_process::advisory::Advisory,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, Read, Seek, SeekFrom, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

fn absent(path: &Path) -> bool {
    fs::symlink_metadata(path).is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
}

fn transcript_path<'a>(name: &'a Value, session: &str) -> Option<&'a Path> {
    let path = Path::new(name.as_str()?);
    let projects = env::var_os("CLAUDE_CONFIG_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or(PathBuf::from(env::var_os("HOME")?).join(".claude"))
        .join("projects");
    if !path.is_absolute()
        || path.file_name()?.to_str()? != format!("{session}.jsonl")
        || path.parent()?.parent()? != projects
        || path.canonicalize().ok()? != path
        || !path.symlink_metadata().ok()?.is_file()
    {
        return None;
    }
    Some(path)
}

// Like agent_leader_quota, inspect at most the last 64 KiB. Leave ambiguous
// events, errors and recovery of rejected turns to the provider adapter.
fn no_rejection(data: &Value, session: &str) -> Option<()> {
    let Some(name) = data.get("transcript_path") else {
        return Some(());
    };
    let path = transcript_path(name, session)?;
    let mut file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let start = file.metadata().ok()?.len().saturating_sub(65536);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut tail = Vec::new();
    file.take(65536).read_to_end(&mut tail).ok()?;
    for line in tail
        .rsplit(|b| *b == b'\n' || *b == b'\r')
        .filter(|s| !s.is_empty())
    {
        let event: Value = serde_json::from_slice(line).ok()?;
        if event["type"] == "assistant" && event["sessionId"] == session {
            if event.get("error").is_some() || event["isApiErrorMessage"] == true {
                return None;
            }
            match event.get("isSidechain") {
                None | Some(Value::Bool(false)) => return Some(()),
                Some(Value::Bool(true)) => {}
                _ => return None,
            }
        }
    }
    Some(())
}

#[path = "prompt_questions.rs"]
mod questions;

fn route_record(project: &Path) -> Option<Value> {
    if env::current_dir().ok()? != project || env::var_os("MORU_LEAD_GUIDANCE_BY_ADAPTER").is_some()
    {
        return None;
    }
    let path = project.join(".moru/cache/advisory-route.json");
    State::safe_path(project, &path)?;
    let record: Value = serde_json::from_str(&State::read(&path, 65536)?).ok()?;
    (record["schema_version"] == 1).then_some(record)
}

fn route_seen(core: &Path, project: &Path, session: &str) -> Option<String> {
    let record = route_record(project)?;
    let digest = Advisory::prompt_digest(core)?;
    record["deliveries"]
        .as_array()?
        .iter()
        .any(|row| row["session_id"] == session && row["digest"] == digest)
        .then_some(digest)
}

// workflow_followup_hint can visit other projects only through this index.
fn prompt_index(project: &Path, state: &Path, session: &str) -> Option<()> {
    let index = state.join("claude-session-projects").join(session);
    State::safe_path(state, &index)?;
    match fs::symlink_metadata(&index) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Some(()),
        Ok(_) => {
            (State::read(&index, 8192)?.trim_end_matches('\n') == project.to_str()?).then_some(())
        }
        _ => None,
    }
}

// Reject only. Never trust these reads for a native answer. After source
// verification finish checks the index, transcript and exact route digest again.
fn claude_candidate(project: &Path, session: &str, data: &Value) -> Option<()> {
    if let Some(name) = data.get("transcript_path") {
        transcript_path(name, session)?;
    }
    prompt_index(project, &state_root()?, session)?;
    route_record(project)?["deliveries"]
        .as_array()?
        .iter()
        .any(|row| row["session_id"] == session)
        .then_some(())
}

fn state_root() -> Option<PathBuf> {
    let value = env::var("MORU_STATE_HOME").unwrap_or_default();
    let state = match Renderer::strip(&value) {
        "" if env::var_os("MORU_UNDER_UNITTEST").is_some() => return None,
        "" => PathBuf::from(env::var_os("HOME")?).join(".moru"),
        path => PathBuf::from(path),
    };
    (state.is_absolute() && state.canonicalize().ok()? == state).then_some(state)
}

fn record(path: &Path, temp: &Path, quoted: &str) -> Option<()> {
    let now = UNIX_EPOCH.elapsed().ok()?.as_secs_f64();
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(temp)
        .ok()?;
    // Creation is the first effect. Suppress later errors like record_request.
    let mode = fs::Permissions::from_mode(0o600);
    if write!(file, "{{\"prompt\": {quoted}, \"recorded_at\": {now:?}}}").is_ok()
        && file.set_permissions(mode).is_ok()
    {
        drop(file);
        let _ = fs::rename(temp, path);
    }
    Some(())
}

pub(super) struct Submission<'a> {
    project: &'a Path,
    session: &'a str,
    claude: bool,
    data: &'a Value,
    prompt: &'a str,
    preserve: bool,
    answer: bool,
}

impl<'a> Submission<'a> {
    pub(super) fn guidance_store_exists() -> Option<bool> {
        Some(state_root()?.join("agent-mailbox").is_dir())
    }

    // History and recording require the verified source root and locks in finish.
    pub(super) fn candidate(
        project: &'a Path,
        runtime: &str,
        session: &'a str,
        data: &'a Value,
    ) -> Option<Self> {
        let claude = runtime == "claude";
        let fields = [
            "cwd",
            "session_id",
            "hook_event_name",
            "prompt",
            "transcript_path",
            "permission_mode",
            "turn_id",
        ];
        if data["hook_event_name"] != "UserPromptSubmit"
            || data["session_id"] != session
            || data["cwd"] != project.to_str()?
            || !session
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
            || data
                .as_object()?
                .iter()
                .any(|(k, v)| !v.is_string() || !fields.contains(&k.as_str()))
            || [
                "MORU_SUB_RUN_EVIDENCE",
                "MORU_WORKER_EVIDENCE",
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_COMMON_DIR",
            ]
            .iter()
            .any(|k| env::var_os(k).is_some())
        {
            return None;
        }
        let prompt = Renderer::strip(data["prompt"].as_str()?);
        if prompt.contains("[moru:lead") {
            return None;
        }
        let preserve = super::preserves_request(prompt);
        if !preserve {
            // Python checks the age of an earlier request for short confirmations.
            let lower = prompt.to_lowercase();
            if "y yes ok okay go continue 1 2 응 네 예 해줘 다해줘 진행 계속 전부"
                .split_ascii_whitespace()
                .any(|s| s == lower)
            {
                return None;
            }
        }
        let answer = claude && questions::answer_first(prompt)?;
        // Keep nonquiet advisories for long or marked-up prompts in Python.
        if answer && (preserve || prompt.starts_with('<')) {
            return None;
        }
        if claude {
            claude_candidate(project, session, data)?;
            // Only reject here. Skip large histories to avoid reading them twice.
            // Finish still checks all claims under lock after source verification.
            let registry = project.join(".moru/run-registry.json");
            if fs::symlink_metadata(registry).is_ok_and(|m| m.is_file() && m.len() <= 4096) {
                drop(StopState::prompt_history(project, session, !answer)?);
            }
        }
        Some(Submission {
            project,
            session,
            claude,
            data,
            prompt,
            preserve,
            answer,
        })
    }

    pub(super) fn finish(self, core: &Path) -> Option<i32> {
        let project = self.project;
        let session = self.session;
        let prompt = self.prompt;
        let state = state_root()?;
        prompt_index(project, &state, session)?;
        let _locks = StopState::prompt_history(project, session, self.claude && !self.answer)?;
        let notice = if self.claude {
            no_rejection(self.data, session)?;
            let digest = route_seen(core, project, session)?;
            self.answer.then(|| format!(
                "Moru workflow route `triage`: read-only answer_first (unchanged; digest {}). No lifecycle needed unless editing.\n",
                &digest[..12]
            ))
        } else {
            None
        };
        if prompt.is_empty() || self.preserve {
            return Some(0);
        }
        let directory = state.join("session-requests");
        let key = format!("{:x}", Sha256::digest(session.as_bytes()));
        let path = directory.join(format!("{}.json", &key[..32]));
        let temp = path.with_extension(format!("{}.tmp", std::process::id()));
        State::safe_path(&state, &path)?;
        if !absent(&path) {
            let old: Value = serde_json::from_str(&State::read(&path, 65536)?).ok()?;
            if old.as_object()?.len() != 2
                || !old["prompt"].is_string()
                || !old["recorded_at"].is_number()
            {
                return None;
            }
        }
        let quoted = serde_json::to_string(prompt).ok()?;
        // record_request uses no lock. The unified entry records first in the
        // advisory and again in deliver. Never replay after the first creation.
        record(&path, &temp, &quoted)?;
        if self.claude {
            let _ = record(&path, &temp, &quoted);
        }
        if let Some(line) = notice {
            let mut out = io::stdout().lock();
            let result = out.write_all(line.as_bytes()).and_then(|_| out.flush());
            return Some(i32::from(result.is_err()));
        }
        Some(0)
    }
}
