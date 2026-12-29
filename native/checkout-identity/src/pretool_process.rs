//! Owner: native pretool ingress for reads, isolated edits and quiet Codex delegation.
//! Allowed: existing query/source/transcript guards, std/JSON. Forbidden: shell
//! evaluation, writes or new policy. Tests: actual generated pretool callbacks.
#[path = "pretool_edit.rs"]
mod edit;
pub(crate) use edit::delivery::settled as settled_delivery;
use crate::pretool_firewall::Firewall;
use crate::callback_replay::CallbackReplay;
use serde_json::Value;
use std::{
    env,
    ffi::OsString,
    io::{self, Read},
    path::Path,
};

pub(crate) struct PretoolProcess;

impl PretoolProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if args.len() != 1 {
            crate::exec_python(launcher, args);
        }
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_err() {
            return CallbackReplay::python(launcher, args, &raw);
        }
        let Ok(payload) = serde_json::from_slice::<Value>(&raw) else {
            return CallbackReplay::python(launcher, args, &raw);
        };
        if Self::plain(launcher, args, &payload) {
            0
        } else {
            CallbackReplay::python(launcher, args, &raw)
        }
    }

    fn plain(launcher: &OsString, args: &[OsString], payload: &Value) -> bool {
        match payload.get("tool_name").and_then(Value::as_str) {
            Some("Edit" | "Write") => return edit::quiet(launcher, &args[0], payload).is_some(),
            Some("apply_patch" | "ApplyPatch") if args[0] == "codex-pretool-gate" => {
                return edit::quiet(launcher, &args[0], payload).is_some()
            }
            Some("spawn_agent" | "followup_task") if args[0] == "codex-pretool-gate" => {
                return quiet_delegation(launcher, payload)
            }
            Some("Bash") => {}
            _ => return false,
        }
        let input = &payload["tool_input"];
        if input
            .get("run_in_background")
            .is_some_and(|v| v.as_bool() != Some(false))
        {
            return false;
        }
        let Some(command) = input.get("command").and_then(Value::as_str) else {
            return false;
        };
        if !possible_reader(command) {
            return edit::active_bash::quiet(launcher, &args[0], payload, command).is_some();
        }
        let Some(cwd) = payload.get("cwd").and_then(Value::as_str) else {
            return false;
        };
        if !Path::new(cwd).is_absolute() || !Path::new(cwd).canonicalize().is_ok_and(|p| p.is_dir())
        {
            return false;
        }
        // Keep whole-command guards ahead of splitting, including arguments
        // that Python can treat as worker scripts or worktree retirement.
        if Firewall::enabled() && Firewall::secret_command(command) {
            return false;
        }
        // hq_lead_effect and unproven_worktree_retirement both require a
        // Python interpreter. Keep even potential interpreter arguments for
        // Python, along with escapes and retirement markers. The closed
        // reader grammar below rejects joined words and substitutions.
        let worker_script = command.contains("agent_sub_run.py")
            && (command.contains("python")
                || command.contains("retire-")
                || command.contains('\\'));
        if worker_script || worker_syntax(command) {
            return false;
        }
        let codex = args[0] == "codex-pretool-gate"
            || env::var("MORU_PRETOOL_RUNTIME").is_ok_and(|s| {
                crate::statusline::Renderer::strip(&s).eq_ignore_ascii_case("codex")
            });
        let effective = if codex {
            let Some(path) = crate::pretool_transcript::cwd(payload, Path::new(cwd), command)
            else {
                return false;
            };
            path
        } else {
            Path::new(cwd).to_owned()
        };
        let Some(executable) = crate::pretool_scope::read_sequence(command, &effective) else {
            return false;
        };
        crate::pretool_guard::CallbackGuard::pretool_ready(launcher, &args[0], executable)
    }
}

// These tools do not enter the edit or shell gates. The visible-worker rule
// runs first, though, and passes denials to the lesson recorder. Keep that
// path in Python. Use the full source guard: the Bash subset omits the rule.
fn quiet_delegation(launcher: &OsString, payload: &Value) -> bool {
    if payload["hook_event_name"] != "PreToolUse"
        || !payload["tool_input"].is_object()
        || !payload["cwd"]
            .as_str()
            .is_some_and(|s| Path::new(s).is_absolute())
    {
        return false;
    }
    let present = |key| env::var_os(key).is_some_and(|v| !v.is_empty());
    if present("MORU_SESSION_ID")
        && present("MORU_ADE_BIN")
        && !env::var_os("MORU_ALLOW_BACKGROUND_AGENTS").is_some_and(|v| v == "1")
    {
        return false;
    }
    crate::pretool_guard::CallbackGuard::root(launcher, "codex-pretool-gate").is_some()
}

// Reject only. A workdir can change a path or shadow a reader, but it cannot
// turn another program into a reader. Let the parser own prefixes and comments.
fn possible_reader(command: &str) -> bool {
    let first = command
        .trim_start_matches([' ', '\t'])
        .split([' ', '\t', '\n', ';', '|', '&'])
        .next()
        .unwrap_or_default();
    first.starts_with('#')
        || first.contains('=')
        || (first == "for" && command.contains("\"$"))
        || matches!(first, "cd" | "pwd" | "git")
        || crate::pretool_files::FileQuery::READERS.contains(&first)
}

fn worker_syntax(command: &str) -> bool {
    if env::var_os("MORU_ADE_BIN").is_some()
        && ["nohup", "setsid", "disown"]
            .iter()
            .any(|s| command.contains(s))
    {
        return true;
    }
    // In injected mode moru_visible_workers inspects script files even when
    // the shell name is an argument, e.g. "echo sh input.sh".
    env::var_os("MORU_HARNESS_MODE").is_some_and(|mode| mode == "injected")
        && command.split_whitespace().any(|word| {
            matches!(
                word.rsplit('/').next(),
                Some("sh" | "bash" | "dash" | "zsh" | "source" | ".")
            )
        })
}
