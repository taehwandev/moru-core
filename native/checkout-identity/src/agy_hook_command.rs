//! owner: AGY run_command translation and quiet Bash admission;
//! allowed imports: shared pretool scope, Python values, local state and std;
//! forbidden imports: command execution, workflow entry, delivery and record writers;
//! callers/tests: agy_hook_process, test_native_adapter_callbacks;
//! verification: forced Python parity, failing interpreter and exact replay.
use crate::{pretool_process::LeaderCheck, pretool_scope, python_json::Value};
use std::{env, path::Path};

pub(super) fn quiet(payload: &Value, args: &Value) -> Option<bool> {
    // agy_hook_state.workspace takes the first entry, even with a second
    // rules workspace. The adapter changes into it before calling the gate.
    let cwd = Path::new(
        payload
            .get("workspacePaths")?
            .as_array()?
            .first()?
            .as_str()?,
    );
    let command = args.get("CommandLine")?.as_str()?;
    if payload.get("conversationId")?.as_str()?.len() > 128
        || !matches!(args.get("IsDaemon"), None | Some(Value::Bool(false)))
        || args.get("Cwd").is_some_and(|v| v.as_str() != cwd.to_str())
        || !cwd.is_absolute()
        || cwd.canonicalize().ok()?.as_os_str() != cwd.as_os_str()
        || !cwd.is_dir()
        || env::split_paths(&env::var_os("PATH")?).any(|p| !p.is_absolute())
        || needs_adapter_gate(command)
    {
        return None;
    }
    LeaderCheck::outside(cwd)?;
    // A read exits _decide before workflow entry, authority, claims or
    // evidence writes. Only edits/closeout deliver docs, and only the prompt
    // and Stop hooks visit the mailbox. Do not even create their lock files.
    pretool_scope::read_sequence(command, cwd)?;
    Some(true)
}

// The two adapter vetoes run before the shared gate, even in advisory mode.
// Leave possible script inspection, raw-agent grants and HQ retirement to it.
fn needs_adapter_gate(command: &str) -> bool {
    command.contains("agent_sub_run.py")
        || command.contains(".env")
        || (env::var_os("MORU_ADE_BIN").is_some()
            && ["nohup", "setsid", "disown"]
                .iter()
                .any(|s| command.contains(s)))
        || (env::var_os("MORU_HARNESS_MODE").is_some_and(|mode| mode == "injected")
            && command
                .split_whitespace()
                .any(|word| word.ends_with("sh") || word.ends_with("source") || word == "."))
}
