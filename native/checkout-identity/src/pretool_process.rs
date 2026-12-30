//! Owner: native pretool ingress for reads, isolated edits and quiet Codex delegation.
//! Allowed: existing query/source/transcript guards, std/JSON. Forbidden: shell
//! evaluation, writes or new policy. Tests: actual generated pretool callbacks.
#[path = "pretool_edit.rs"]
mod edit;
#[path = "pretool_leader.rs"]
mod leader;
#[path = "pretool_leader_shell.rs"]
mod leader_shell;
use crate::callback_replay::CallbackReplay;
use crate::pretool_firewall::Firewall;
pub(crate) use edit::delivery::settled as settled_delivery;
pub(crate) use leader::LeaderCheck;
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
        // The gate inspects the original text even when the kind reader
        // would accept the entire sequence. Keep both Bash paths behind it.
        if guarded_command(command) {
            return quoted_reader(command)
                && edit::active_bash::quiet(launcher, &args[0], payload, command, true).is_some();
        }
        if !possible_reader(command) {
            return edit::active_bash::quiet(launcher, &args[0], payload, command, false).is_some();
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
        let Some(leader) = LeaderCheck::read(&effective) else {
            return false;
        };
        // A leader passes only with both proofs: its own allowlist here and
        // the ordinary read below. Recorded activity stays with Python.
        if leader.leads() && !leader_shell::reads(command) {
            return false;
        }
        let Some(executable) = crate::pretool_scope::read_sequence(command, &effective) else {
            return !leader.leads()
                && edit::active_bash::quiet(launcher, &args[0], payload, command, false).is_some();
        };
        crate::pretool_guard::CallbackGuard::pretool_ready(launcher, &args[0], executable)
            && (!leader.leads() || leader.confirm(&effective).is_some())
    }
}

fn guarded_command(command: &str) -> bool {
    if command.len() > 16384 {
        return true;
    }
    // Same necessary condition as unsafe_termination. Check CLI names
    // across all word boundaries, including braces in the worker lexer.
    let text = command.replace("\\\n", "").replace(['\'', '"', '\\'], "");
    (text.contains("kill")
        && (text.matches("kill").count() != command.matches("skill").count()
            || !edit::active_bash::Words::direct_stages(command, false)))
        || text
            .split(|c: char| c.is_whitespace() || ";&|(){}<>#".contains(c))
            .any(|word| matches!(basename(word), "claude" | "codex"))
        || (text
            .split([';', '&', '|', '(', ')', '\n', '<', '>'])
            .any(possible_build)
            && !edit::active_bash::Words::module_arguments(command))
}

// The raw scan sees separators inside search patterns. The process and
// build lexers preserve those quoted operands. Require both the stage proof
// and the full reader check under a writable binding for this exception.
fn quoted_reader(command: &str) -> bool {
    if command.len() > 16384 || !command.contains(['\'', '"']) || worker_syntax(command) {
        return false;
    }
    let text = command.replace(['\'', '"', '\\'], "");
    text.matches("kill").count() == command.matches("skill").count()
        && !text.contains("agent_sub_run.py")
        && !text.contains(".env")
        && !text
            .split(|c: char| c.is_whitespace() || ";&|(){}<>#".contains(c))
            .any(|w| {
                matches!(
                    basename(w),
                    "claude" | "codex" | "agy" | "agy-real" | "grok"
                )
            })
        && edit::active_bash::Words::direct_stages(command, true)
}

fn basename(word: &str) -> &str {
    Path::new(word)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
}

// agent_build_guard peels assignments, clauses and wrappers before
// agent_build_queue checks the program. Overestimate executable positions
// around quoted separators. The closed parsers still have to prove syntax.
fn possible_build(stage: &str) -> bool {
    let mut words = stage.split_ascii_whitespace();
    while let Some(word) = words.next() {
        let name = basename(word);
        match name {
            "command" | "!" | "if" | "elif" | "then" | "else" | "while" | "until" | "for"
            | "do" | "{" | "builtin" | "noglob" => continue,
            _ if word.starts_with('-') || word.contains('=') => continue,
            "env" | "exec" | "time" | "nohup" | "setsid" | "sh" | "bash" | "dash" | "ksh"
            | "zsh" | "swift-build" | "swift-test" | "swiftc" | "swift-frontend" | "xcodebuild"
            | "pytest" | "jest" | "vitest" | "make" | "ninja" | "gradle" | "gradlew" | "tsx"
            | "tsc" | "npm" | "pnpm" | "yarn" | "bun" | "npx" | "next" | "swift" | "cargo"
            | "go" => return true,
            "node" => return !matches!(words.next(), Some("-e" | "--eval" | "-p" | "--print")),
            _ if name.starts_with("python") => {
                return words.any(|arg| {
                    let script = basename(arg);
                    arg == "-m"
                        || (script.starts_with("build-") || script.starts_with("package-"))
                            && script.ends_with(".py")
                });
            }
            _ => {
                let stem = name
                    .split(|c: char| !c.is_alphanumeric() && c != '_')
                    .next();
                return matches!(
                    name.to_ascii_lowercase().as_str(),
                    "unity" | "unity.exe" | "il2cpp" | "il2cpp.exe"
                ) || word != "test"
                    && matches!(
                        stem,
                        Some("build" | "builds" | "test" | "tests" | "package" | "packages")
                    );
            }
        }
    }
    false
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
    if !env::var_os("MORU_HARNESS_MODE").is_some_and(|mode| mode == "injected") {
        return false;
    }
    let mut words = command.split_whitespace().peekable();
    while let Some(word) = words.next() {
        // _SCRIPT_RUN requires a filename after the dot. Whitespace may
        // include a newline, but a pipe or command separator ends the match.
        if word == "." && words.peek().is_none_or(|s| s.starts_with([';', '|', '&'])) {
            continue;
        }
        if matches!(
            word.rsplit('/').next(),
            Some("sh" | "bash" | "dash" | "zsh" | "source" | ".")
        ) {
            return true;
        }
    }
    false
}
