//! owner: single local Python script under active Bash workflow admission;
//! allowed imports: pretool isolation, session and activity guards, std, serde_json;
//! forbidden imports: execution, new authority, query parsing, lifecycle transitions;
//! callers/tests: PretoolProcess, test_native_pretool_active_bash;
//! verification: generated launcher parity, raw replay, state and failing Python.
use super::{absent, identifier, isolated, lock, ordinary, records::Record, run, CallbackGuard};
use super::{Renderer, State, OVERRIDES};
use serde_json::Value;
use std::{
    env,
    ffi::OsStr,
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

// Accept exactly two words. Even ordinary filenames can select a Moru
// control script, a build guard or a publication. No flags or shell syntax.
const RESERVED: &str = "agent worker claude codex agy grok gemini moru hq shell bash nohup \
    setsid disown spawn process exec kill pid stop signal sudo eval git push publish release \
    deploy upload tag merge gh vercel sign notarize build make test package compile install \
    cargo gradle xcode npm run workflow project-discover live_device path_claims figma setup \
    hook secret token password passwd credential private key auth ssh env remove unlink delete \
    trash discard purge clean retire wipe rm mv";

fn script(command: &str) -> Option<&str> {
    let relative = command.strip_prefix("python3 ")?;
    let (dir, name) = relative.strip_suffix(".py")?.split_once('/')?;
    for part in [dir, name] {
        if part.starts_with('-') || part.len() > 64 || !identifier(part) {
            return None;
        }
    }
    let lower = relative.to_ascii_lowercase();
    (!RESERVED.split_whitespace().any(|word| lower.contains(word))).then_some(relative)
}

fn local_script(root: &Path, relative: &str) -> Option<PathBuf> {
    // path_arguments also inspects the program as a relative target and
    // the slash suffix as an independent absolute path, even for dir/file.py.
    absent(&root.join("python3"))?;
    let target = root.join(relative);
    let slash = Path::new("/");
    absent(&slash.join(target.file_name()?))?;
    for marker in [
        ".git",
        ".agents",
        ".moru",
        "AGENTS.md",
        "CLAUDE.md",
        "CODEX.md",
    ] {
        absent(&slash.join(marker))?;
    }
    ordinary(root, &target, false)?;
    // A Python alias resolving to the launcher or another Moru program
    // could select runtime control. Leave any unusual lookup to Python.
    for dir in env::split_paths(&env::var_os("PATH")?) {
        match dir.join("python3").canonicalize() {
            Ok(p) => {
                let suffix = p.file_name()?.to_str()?.strip_prefix("python3")?;
                if !suffix.bytes().all(|c| c.is_ascii_digit() || c == b'.') {
                    return None;
                }
            }
            Err(e) if e.kind() == ErrorKind::NotFound => {}
            _ => return None,
        }
    }
    Some(target)
}

fn global_state(runtime: &str) -> Option<PathBuf> {
    if env::var_os("MORU_PRETOOL_RUNTIME").is_some_and(|v| v != runtime)
        || env::vars_os().any(|(key, _)| {
            let key = key.to_string_lossy();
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
) -> Option<()> {
    let relative = script(command)?;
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
    let target = local_script(root, relative)?;
    if !isolated(root)? {
        return None;
    }
    CallbackGuard::root(launcher, "python3")?;
    let state = root.join(".moru");
    State::safe_path(root, &state.join(".state.lock"))?;
    State::safe_path(root, &state.join("run-registry.json"))?;
    let _project = lock(&state.join(".state.lock.lock"))?;
    let _registry = lock(&state.join(".run-registry.json.lock"))?;
    // Like leader_project and the Edit path, an ancestor's HQ owner
    // can govern only a session carrying the app's session identity.
    if env::var_os("MORU_SESSION_ID").is_some() {
        for dir in root.ancestors().take(12) {
            absent(&dir.join(".moru/hq/owner.json"))?;
        }
    }
    // Keep both locks through the last admission check and the two
    // activity records. Bash never pays the file budget or Edit checkpoint.
    let run_dir = run::admitted(root, runtime, session, false)?;
    State::empty(&state.join("claims"))?;
    let writes = Record::activity(root, &global, session, &target, false)?;
    local_script(root, relative)?;
    if !isolated(root)? || run::admitted(root, runtime, session, false)? != run_dir {
        return None;
    }
    for write in writes {
        write.apply();
    }
    Some(())
}
