//! owner: warm UserPromptSubmit admission, answer-first notice and request recording;
//! allowed imports: std, libc, sha2, serde_json, LocalState, StopState, Renderer, workflow advisory;
//! forbidden imports: authorization, run mutation, provider and delivery APIs;
//! callers/tests: MailboxProcess, test_native_prompt_submit;
//! verification: isolated Python parity, failed interpreter and exact stdin replay.
use crate::{
    callback_state::{LocalLock, LocalState as State},
    statusline::Renderer,
    stop_state::StopState,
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

const ROUTE: &str = ".moru/cache/advisory-route.json";

fn route_record(project: &Path) -> Option<Vec<Value>> {
    if env::current_dir().ok()? != project || env::var_os("MORU_LEAD_GUIDANCE_BY_ADAPTER").is_some()
    {
        return None;
    }
    let path = project.join(ROUTE);
    State::safe_path(project, &path)?;
    if absent(&path) && path.parent()?.is_dir() {
        return Some(Vec::new());
    }
    let mut record: Value = serde_json::from_str(&State::read(&path, 65536)?).ok()?;
    (record["schema_version"] == 1 && record.as_object()?.len() == 2).then_some(())?;
    let rows = record["deliveries"].as_array_mut()?;
    (rows.len() <= 32).then(|| std::mem::take(rows))
}

// workflow_advisory_echo uses json.dumps(sort_keys=True) and a 32-session FIFO.
// Restrict strings to the unescaped ASCII subset shared by both serializers.
fn receipt(mut rows: Vec<Value>, session: &str, digest: &str) -> Option<String> {
    rows.retain(|row| row["session_id"] != session);
    rows.push(serde_json::json!({"session_id":session, "digest":digest}));
    let mut entries = Vec::new();
    for row in rows.iter().skip(rows.len().saturating_sub(32)) {
        let id = row["session_id"].as_str()?;
        let hash = row["digest"].as_str()?;
        if row.as_object()?.len() != 2
            || id.is_empty()
            || !id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
            || hash.len() != 64
            || !hash.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return None;
        }
        entries.push(format!(r#"{{"digest": "{hash}", "session_id": "{id}"}}"#));
    }
    Some(format!(
        r#"{{"deliveries": [{}], "schema_version": 1}}"#,
        entries.join(", ")
    ))
}

fn save_receipt(path: &Path, content: &str) -> io::Result<()> {
    let temp = path.with_extension(format!("{}.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temp)?;
    file.write_all(content.as_bytes())?;
    drop(file);
    fs::rename(temp, path)
}

// Only Claude action prompts ask workflow_followup_hint about other projects.
// Snapshot session_projects in file order and reject ambiguous spellings.
fn prompt_index(state: &Path, session: &str) -> Option<Vec<PathBuf>> {
    let index = state.join("claude-session-projects").join(session);
    State::safe_path(state, &index)?;
    if absent(&index) {
        return Some(Vec::new());
    }
    let raw = State::read(&index, 65536)?;
    let mut roots = Vec::new();
    for line in raw.split_terminator('\n') {
        let root = Path::new(line);
        if roots.len() >= 512
            || !root.is_absolute()
            || Renderer::strip(line) != line
            || line.contains(['\u{2028}', '\u{2029}'])
            || line.chars().any(char::is_control)
            || line
                .split('/')
                .skip(1)
                .any(|part| matches!(part, "" | "." | ".."))
        {
            return None;
        }
        if !roots.iter().any(|p| p == root) {
            roots.push(root.to_owned());
        }
    }
    Some(roots)
}

fn histories(
    project: &Path,
    state: &Path,
    session: &str,
    claude: bool,
    followup: bool,
) -> Option<Vec<LocalLock>> {
    let roots = prompt_index(state, session)?;
    let runtime = Some(if claude { "claude" } else { "codex" });
    let sub_run = env::var_os("MORU_SUB_RUN_EVIDENCE").map(PathBuf::from);
    let (mut locks, mut completed, mut suppressed) =
        StopState::submission_history(project, session, followup, runtime, sub_run.as_deref())?;
    if followup {
        if roots.len() > 32 {
            return None;
        }
        let mut missing = Vec::new();
        for root in roots.iter().filter(|root| *root != project) {
            // Python returns immediately on a blocking binding, even when
            // an earlier project had a completed run.
            if suppressed {
                break;
            }
            State::safe_path(Path::new("/"), root)?;
            if absent(root) {
                missing.push(root);
            } else {
                if root.canonicalize().ok()? != *root || !root.is_dir() {
                    return None;
                }
                let (held, done, blocked) =
                    StopState::submission_history(root, session, true, runtime, None)?;
                locks.extend(held);
                completed |= done;
                suppressed |= blocked;
            }
        }
        if (completed && !suppressed)
            || missing.iter().any(|root| !absent(root))
            || prompt_index(state, session)? != roots
        {
            return None;
        }
    }
    Some(locks)
}

// Reject only. Never trust these reads for a native answer. After source
// verification finish checks the index, transcript and exact route digest again.
fn claude_candidate(project: &Path, session: &str, data: &Value) -> Option<()> {
    if let Some(name) = data.get("transcript_path") {
        transcript_path(name, session)?;
    }
    prompt_index(&state_root()?, session)?;
    route_record(project).map(|_| ())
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
                drop(StopState::submission_history(
                    project,
                    session,
                    !answer,
                    Some("claude"),
                    None,
                )?);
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

    pub(super) fn finish(
        self,
        core: &Path,
        guidance: Option<(PathBuf, String, String)>,
    ) -> Option<i32> {
        let project = self.project;
        let session = self.session;
        let prompt = self.prompt;
        let state = state_root()?;
        let _locks = histories(
            project,
            &state,
            session,
            self.claude,
            self.claude && !self.answer,
        )?;
        let mut delivery = None;
        let mut notice = None;
        if self.claude {
            no_rejection(self.data, session)?;
            let rows = route_record(project)?;
            let (digest, text) = Advisory::prompt_route(core)?;
            if self.answer {
                notice = Some(format!(
                    "Moru workflow route `triage`: read-only answer_first (unchanged; digest {}). No lifecycle needed unless editing.\n",
                    &digest[..12]
                ));
            } else if !rows
                .iter()
                .any(|row| row["session_id"] == session && row["digest"] == digest)
            {
                delivery = Some(receipt(rows, session, &digest)?);
                notice = Some(format!("{}\n", Renderer::strip(&text)));
            }
        }
        if let Some((_, _, context)) = &guidance {
            notice = Some(if self.claude {
                match notice {
                    Some(line) => format!("{line}\n{context}\n"),
                    None => format!("{context}\n"),
                }
            } else {
                let quoted = serde_json::to_string(context).ok()?;
                format!("{{\"hookSpecificOutput\": {{\"hookEventName\": \"UserPromptSubmit\", \"additionalContext\": {quoted}}}}}\n")
            });
        }
        if !prompt.is_empty() && !self.preserve {
            self.record_prompt(&state)?;
        }
        // No decline after recording or attempting output. The mailbox proof
        // excludes packets, so there is no lease to acquire or acknowledge.
        if let Some(line) = notice {
            let mut out = io::stdout().lock();
            if out
                .write_all(line.as_bytes())
                .and_then(|_| out.flush())
                .is_err()
            {
                return Some(1);
            }
            if let Some(content) = delivery {
                let _ = save_receipt(&project.join(ROUTE), &content);
            }
            if let Some((path, digest, _)) = guidance {
                let _ = save_guidance(&path, &digest);
            }
        }
        Some(0)
    }

    fn record_prompt(&self, state: &Path) -> Option<()> {
        let session = self.session;
        let prompt = self.prompt;
        let directory = state.join("session-requests");
        let key = format!("{:x}", Sha256::digest(session.as_bytes()));
        let path = directory.join(format!("{}.json", &key[..32]));
        let temp = path.with_extension(format!("{}.tmp", std::process::id()));
        State::safe_path(state, &path)?;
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
        Some(())
    }
}

// atomic_write_json is unlocked and best effort, after stdout flush.
fn save_guidance(path: &Path, digest: &str) -> io::Result<()> {
    let temp = path.with_extension(format!("json.{}.tmp", std::process::id()));
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temp)?;
    let result = (|| {
        writeln!(file, "{{\n  \"sha256\": \"{digest}\"\n}}")?;
        file.set_permissions(fs::Permissions::from_mode(0o600))?;
        drop(file);
        fs::rename(&temp, path)
    })();
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}
