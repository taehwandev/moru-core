//! owner: quiet Claude post-tool observations; allowed imports: local state, registry, artifact encoding, atomic siblings, JSON, std;
//! forbidden imports: command execution, lifecycle transitions, test attestation;
//! callers/tests: quiet_hook_process, test_native_claude_post;
//! verification: Python-free non-test callbacks, byte-identical state and pre-effect replay.
#[path = "claude_post_active.rs"]
mod active;
pub(crate) use active::Opening;
#[path = "claude_post_idle.rs"]
mod idle;
#[path = "claude_post_non_runner.rs"]
mod non_runner;
#[path = "claude_post_target.rs"]
mod target;
use crate::{
    atomic_sibling::AtomicSibling, callback_state::LocalState, discovery_fs::DiscoveryFs,
    pending_publication_receipt::PendingPublicationReceipt as Artifact, python_json::PythonJson,
    python_text::PythonText, registry_read::RegistryRead,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    env,
    ffi::CString,
    fs::File,
    io::{ErrorKind, Read},
    path::{Path, PathBuf},
};

pub(super) fn observe(raw: &[u8], verify_sources: impl FnOnce(bool) -> bool) -> Option<bool> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    let tool = payload["tool_name"].as_str().unwrap_or_default();
    match payload["hook_event_name"].as_str()? {
        "SessionStart" if payload["source"].as_str()? == "compact" => {
            return verify_sources(false).then_some(true)
        }
        "PostToolUse" => {}
        "PostToolUseFailure" => {
            // Guard Python's integer limit for any exit code, including Unicode digits.
            if let Some(error) = payload.get("error") {
                let error = error.as_str()?;
                if error.len() > 640 {
                    let mut runs = error.split(|c| !PythonText::decimal(c));
                    if tool != "Bash" || runs.any(|digits| digits.chars().count() > 640) {
                        return None;
                    }
                }
            }
        }
        _ => return None,
    }
    let sources_current = || verify_sources(tool == "Bash");
    if matches!(tool, "Read" | "Grep" | "Glob") {
        return sources_current().then_some(true);
    }
    let session = payload["session_id"].as_str()?;
    if session.is_empty() || env::var_os("MORU_WORKER_EVIDENCE").is_some() {
        return None;
    }
    if matches!(tool, "Edit" | "Write") {
        return active::close(&payload, session, sources_current);
    }
    if env::var_os("MORU_SUB_RUN_EVIDENCE").is_some() {
        return None;
    }
    let input = payload.get("tool_input")?.as_object()?;
    if tool != "Bash" || input.contains_key("file_path") || input.contains_key("notebook_path") {
        return None;
    }
    let command = input.get("command")?.as_str()?;
    if !non_test(command)
        && !crate::observed_test_runners::excludes_tests(command)
        && !non_runner_chain(command)
        && !non_runner::excludes(command)
    {
        return idle::unbound(&payload, session, sources_current);
    }
    sources_current().then_some(())?;
    let project = project_root(Path::new(payload.get("cwd")?.as_str()?))?;
    if let Some(run) = bound_run(&project, session)? {
        record(&run)?;
    }
    Some(true)
}

// A literal first word and a single segment suffice for these non-runners.
// Never infer a test result, including from a masked or wrapped test.
fn non_test(command: &str) -> bool {
    if command.contains([';', '&', '|', '\n', '\r', '\0']) {
        return false;
    }
    let mut words = command.split([' ', '\t']).filter(|word| !word.is_empty());
    match words.next() {
        Some(
            "cat" | "ls" | "pwd" | "rg" | "grep" | "find" | "head" | "tail" | "wc" | "sed" | "nl"
            | "sort" | "echo" | "printf" | "du" | "stat" | "file" | "which",
        ) => true,
        Some("git") => match words.next() {
            Some("status" | "log" | "show" | "rev-parse" | "ls-files" | "branch") => true,
            Some("diff") => !command.contains("--check") && !command.contains(['\\', '\'', '"']),
            _ => false,
        },
        _ => false,
    }
}

// A runner name in a reader's arguments or words from separate segments
// can trip the whole-command filter. Only split at unambiguous boundaries.
fn non_runner_chain(command: &str) -> bool {
    if command.contains(['\\', '#', '\r', '\0', '>']) {
        return false;
    }
    let mut seen = false;
    for segment in command.split([';', '&', '|', '\n']) {
        let part = segment.trim_matches([' ', '\t']);
        if part.is_empty() {
            continue;
        }
        let mut quote = None;
        for ch in part.chars().filter(|c| matches!(c, '\'' | '"')) {
            match quote {
                None => quote = Some(ch),
                Some(open) if open == ch => quote = None,
                _ => {}
            }
        }
        if quote.is_some()
            || !(non_test(part) || crate::observed_test_runners::excludes_tests(part))
        {
            return false;
        }
        seen = true;
    }
    seen
}

fn project_root(cwd: &Path) -> Option<PathBuf> {
    if !cwd.is_absolute() || !cwd.is_dir() {
        return None;
    }
    let cwd = DiscoveryFs::resolve(cwd)?;
    // A local .moru at the nearest Git root proves Python's prefer_git_root,
    // including when a subdirectory has its own AGENTS.md.
    let project = cwd.ancestors().find(|p| p.join(".git").exists())?;
    let state = project.join(".moru");
    let home = PathBuf::from(env::var_os("HOME")?).join(".moru");
    if LocalState::absent_dir(&state)? || state == DiscoveryFs::resolve_allow_missing(&home)? {
        return None;
    }
    if let Ok(global) = env::var("MORU_STATE_HOME") {
        let global = crate::statusline::Renderer::strip(&global);
        if !global.is_empty() && state == DiscoveryFs::resolve_allow_missing(Path::new(global))? {
            return None;
        }
    }
    for marker in ["moru-root", "projects.json", "bin/moru-hook"] {
        if state.join(marker).try_exists().ok()? {
            return None;
        }
    }
    Some(project.to_owned())
}

fn bound_run(project: &Path, session: &str) -> Option<Option<PathBuf>> {
    let state = project.join(".moru");
    for name in [".state.lock", "preflight.json"] {
        LocalState::safe_path(&state, &state.join(name))?;
    }
    // Python opens existing locks a+b. A read-only flock alone is insufficient.
    let dir = AtomicSibling::open_directory(&state)?;
    for lock in [c".state.lock.lock", c".run-registry.json.lock"] {
        let file = AtomicSibling::open_relative(&dir, lock, libc::O_RDWR | libc::O_APPEND)?;
        if !file.metadata().ok()?.is_file() {
            return None;
        }
    }
    // The shared reader holds project then registry lock only for the snapshot.
    let snapshot = RegistryRead::inspect(
        "bindings",
        &json!({
            "state_dir": state.to_str()?,
            "legacy_key": format!("{:x}", Sha256::digest(b".moru/preflight.json")),
            "states": ["running", "paused", "resuming"],
        }),
    )?;
    let rows = snapshot.as_array()?;
    if rows.is_empty() {
        return Some(None);
    }
    let mut claims = Vec::new();
    let mut generations = Vec::new();
    for row in rows {
        let [key, run] = row.as_array()?.as_slice() else {
            return None;
        };
        let name = run.get("evidence_name")?;
        if name != "preflight.json" {
            return None;
        }
        claims.push([key, run.get("run_id")?, name]);
        generations.push(run.get("resume_generation")?.as_i64()?);
    }
    let matches = RegistryRead::inspect(
        "evidence-session-matches",
        &json!({
            "project": project.to_str()?, "claims": claims, "generations": generations,
            "runtime": "claude", "session": session,
        }),
    )?;
    let index = match matches.as_array()?.as_slice() {
        // Every claim was read and none belongs to this session. The reader
        // declines on uncertainty, so Python would also record nothing.
        [] => return Some(None),
        [index] => index,
        _ => return None,
    };
    let id = claims.get(index.as_u64()? as usize)?[1].as_str()?;
    Some(Some(state.join("runs").join(id)))
}

fn record(run: &Path) -> Option<()> {
    let dir = AtomicSibling::open_directory(run)?;
    let target = c"observed-tests.json";
    let mut entries = Vec::new();
    match AtomicSibling::open_relative_result(&dir, target, libc::O_RDONLY) {
        Ok(file) => {
            if !file.metadata().ok()?.is_file() {
                return None;
            }
            let mut raw = Vec::new();
            file.take(262145).read_to_end(&mut raw).ok()?;
            if raw.len() > 262144 {
                return None;
            }
            let old: Value = serde_json::from_slice(&raw).ok()?;
            if old.get("schema_version")?.as_u64()? != 2 || !Artifact::lossless(&old) {
                return None;
            }
            for entry in old.get("entries")?.as_array()?.iter().rev() {
                if entry.get("is_test_command")?.as_bool()? {
                    entries.push(entry.clone());
                    if entries.len() == 32 {
                        break;
                    }
                }
            }
            entries.reverse();
        }
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(_) => return None,
    }
    let payload = json!({"schema_version": 2, "observer_active": true, "entries": entries});
    if !Artifact::artifact_safe(&payload)
        || !Artifact::safe_artifact_text(run.join("observed-tests.json").to_str()?)
    {
        return None;
    }
    let bytes = Artifact::encode(payload)?;
    let mut random = [0u8; 16];
    File::open("/dev/urandom")
        .ok()?
        .read_exact(&mut random)
        .ok()?;
    let nonce = u128::from_be_bytes(random);
    let temporary = CString::new(format!("observed-tests.json.{nonce:032x}.tmp")).ok()?;
    // The Python observer swallows write failures. Once replacement starts
    // the request is consumed, even on error. No replay after an effect.
    let _ = AtomicSibling::Private.replace(&dir, &temporary, target, bytes.as_bytes());
    Some(())
}

#[cfg(test)]
mod tests {
    use super::{non_test, observe};

    #[test]
    fn edits_decline_without_source_io_and_observations_require_it() {
        for tool in ["Edit", "Write", "MultiEdit", "NotebookEdit"] {
            let input = format!(r#"{{"hook_event_name":"PostToolUse","tool_name":"{tool}"}}"#);
            assert_eq!(
                observe(input.as_bytes(), |_| panic!("hashed sources")),
                None
            );
        }
        for command in [
            "python3 -B -m unittest test_fixture",
            "cargo test",
            "pytest",
        ] {
            let input = serde_json::json!({
                "hook_event_name": "PostToolUse", "tool_name": "Bash",
                "session_id": "example", "tool_input": {"command": command},
            });
            assert_eq!(
                observe(input.to_string().as_bytes(), |_| panic!("hashed sources")),
                None
            );
        }
        for tool in ["Read", "Grep", "Glob", "Bash"] {
            let input = serde_json::json!({
                "hook_event_name": "PostToolUse", "tool_name": tool,
                "session_id": "example", "tool_input": {"command": "ls"},
            })
            .to_string();
            let mut checked = false;
            let outcome = observe(input.as_bytes(), |bash| {
                assert_eq!(bash, tool == "Bash");
                checked = true;
                false
            });
            assert!(checked);
            assert_eq!(outcome, None);
        }
    }

    #[test]
    fn accepts_single_non_runners() {
        for command in [
            "git status --short",
            "git diff --stat",
            "rg 'test' src",
            "ls -a",
        ] {
            assert!(non_test(command));
        }
    }

    #[test]
    fn rejects_runners_and_ambiguous_shell() {
        for command in [
            "git diff --check",
            "git diff '--check'",
            "git diff --ch\\eck",
            "pytest",
            "env cargo test",
            "rg x && npm test",
            "echo x\npytest",
            "git status | pytest",
            "ls ; git diff --check",
            "python3 -m unittest",
            "echo '&&' pytest",
        ] {
            assert!(!non_test(command));
        }
    }
}
