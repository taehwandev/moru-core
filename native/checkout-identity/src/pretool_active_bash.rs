//! owner: non-read Bash activity under active workflow admission;
//! allowed imports: pretool isolation, session and activity guards, std, serde_json;
//! forbidden imports: execution, new authority, query parsing, lifecycle transitions;
//! callers/tests: PretoolProcess, test_native_pretool_active_bash;
//! verification: generated launcher parity, raw replay, state and failing Python.
use super::{identifier, isolated, lock, records::Record, run, CallbackGuard};
use super::{Renderer, State, OVERRIDES};
use serde_json::Value;
use std::{
    env,
    ffi::OsStr,
    fs,
    path::{Path, PathBuf},
};

#[path = "pretool_operands.rs"]
mod operands;
#[path = "pretool_bound_program.rs"]
mod program;
#[path = "pretool_bound_scope.rs"]
mod scope;
#[path = "pretool_shell_words.rs"]
mod words;

pub(in super::super) use words::Words;

fn global_state(runtime: &str) -> Option<PathBuf> {
    if env::var_os("MORU_PRETOOL_RUNTIME").is_some_and(|v| v != runtime)
        || env::vars_os().any(|(key, _)| {
            let key = key.to_string_lossy();
            if key == "MORU_SCOPE_FIREWALL" {
                return false;
            }
            OVERRIDES
                .split_whitespace()
                .any(|prefix| key.starts_with(prefix))
                || key.starts_with("MORU_HQ_")
                || key == "MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS"
        })
    {
        return None;
    }
    let global = match env::var_os("MORU_STATE_HOME") {
        Some(value) if Renderer::strip(value.to_str()?) == value.to_str()? => PathBuf::from(value),
        Some(_) => return None,
        None => PathBuf::from(env::var_os("HOME")?).join(".moru"),
    };
    (global.is_absolute()
        && global.components().collect::<PathBuf>().as_os_str() == global.as_os_str())
    .then_some(global)
}

pub(in super::super) fn quiet(
    launcher: &OsStr,
    alias: &OsStr,
    payload: &Value,
    command: &str,
    guarded_read: bool,
) -> Option<()> {
    use crate::pretool_firewall::Firewall;
    if Firewall::enabled() && Firewall::secret_command(command) {
        return None;
    }
    let runtime = alias.to_str()?.strip_suffix("-pretool-gate")?;
    let session = payload.get("session_id")?.as_str()?;
    let root = Path::new(payload.get("cwd")?.as_str()?);
    let input = payload.get("tool_input")?.as_object()?;
    if !matches!(runtime, "claude" | "codex")
        || session.len() > 128
        || !identifier(session)
        || payload.get("agent_id").is_some()
        || payload
            .get("hook_event_name")
            .is_some_and(|v| v != "PreToolUse")
        || input.keys().any(|k| {
            !matches!(
                k.as_str(),
                "command" | "run_in_background" | "description" | "timeout"
            )
        })
        || input.get("description").is_some_and(|v| !v.is_string())
        || input.get("timeout").is_some_and(|v| !v.is_u64())
        || env::current_dir().ok()?.as_os_str() != root.as_os_str()
        || root.canonicalize().ok()?.as_os_str() != root.as_os_str()
    {
        return None;
    }
    if let Some(path) = payload.get("transcript_path") {
        if !fs::symlink_metadata(path.as_str()?).ok()?.is_file() {
            return None;
        }
    }
    if runtime == "codex"
        && crate::pretool_transcript::cwd(payload, root, command)?.as_os_str() != root.as_os_str()
    {
        return None;
    }
    let global = global_state(runtime)?;
    if guarded_read {
        let inspect = || {
            isolated(root)?.then_some(())?;
            crate::pretool_scope::read_sequence(command, root)?;
            let mut projects = operands::Projects::new(&global)?;
            for word in Words::split(command)? {
                if word.contains('/')
                    || word.starts_with('~')
                    || (!word.starts_with('-') && !word.contains('\\') && !Words::separator(&word))
                {
                    projects.operand(root, &word)?;
                }
            }
            projects.roots.iter().all(|p| p == root).then_some(projects)
        };
        let initial = inspect()?;
        CallbackGuard::root(launcher, "python3")?;
        confirmed(root, runtime, session, || {
            (inspect()? == initial).then_some(())
        })?;
        return Some(());
    }
    let scope = scope::Scope::inspect(command, root, &global)?;
    if scope.kind == "read_only" || scope.projects.roots != [root] || !isolated(root)? {
        return None;
    }
    CallbackGuard::root(launcher, "python3")?;
    record(root, &global, runtime, session, || {
        if scope::Scope::inspect(command, root, &global)? != scope || !isolated(root)? {
            return None;
        }
        Some(())
    })
}

fn locked(root: &Path) -> Option<(fs::File, fs::File)> {
    let state = root.join(".moru");
    State::safe_path(root, &state.join(".state.lock"))?;
    State::safe_path(root, &state.join("run-registry.json"))?;
    let project = lock(&state.join(".state.lock.lock"))?;
    let registry = lock(&state.join(".run-registry.json.lock"))?;
    Some((project, registry))
}

fn record(
    root: &Path,
    global: &Path,
    runtime: &str,
    session: &str,
    recheck: impl FnOnce() -> Option<()>,
) -> Option<()> {
    let _locks = confirmed(root, runtime, session, recheck)?;
    // Bash never pays the file budget or an Edit checkpoint. From the
    // first best-effort write onward replay is no longer possible.
    let writes = Record::activity(root, global, session, root, false)?;
    for write in writes {
        write.apply();
    }
    Some(())
}

fn confirmed(
    root: &Path,
    runtime: &str,
    session: &str,
    recheck: impl FnOnce() -> Option<()>,
) -> Option<(fs::File, fs::File)> {
    let leader = super::super::LeaderCheck::outside(root)?;
    let claims = root.join(".moru/claims");
    let claim = {
        let _locks = locked(root)?;
        State::empty(&claims)?;
        run::Admission::bash(root, runtime, session)?
    };
    // Between lookups a peer may complete, or this binding may be
    // revoked. Re-evaluate paths without blocking registry writers.
    recheck()?;
    let _locks = locked(root)?;
    leader.confirm(root)?;
    State::empty(&claims)?;
    if run::Admission::bash(root, runtime, session)? != claim {
        return None;
    }
    Some(_locks)
}

#[cfg(test)]
#[path = "pretool_bound_tests.rs"]
mod tests;
