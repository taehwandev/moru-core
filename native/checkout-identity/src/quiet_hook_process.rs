//! owner: quiet Muse, Grok and Claude callbacks; allowed imports: callback guard/state, identity, replay, PythonJson, Claude post observer, std;
//! forbidden imports: tool execution, policy writers and session writes outside the Claude post observer;
//! callers/tests: stable launcher, test_grok_hook_adapter, test_muse_setup, test_native_doc_transcript, test_native_claude_post, test_native_adapter_callbacks;
//! verification: silent Claude observations, empty read verdicts and exact replay for all other inputs.
#[path = "claude_post_tool.rs"]
mod claude_post_tool;
pub(crate) use claude_post_tool::Opening;
use crate::{
    callback_replay::CallbackReplay, pretool_guard::CallbackGuard, python_json::PythonJson,
};
use std::{
    ffi::OsString,
    io::{self, Read, Write},
};

const MAX_INPUT: usize = 128 * 1024;

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
    type Check = fn(&[u8], &dyn Fn() -> bool) -> Option<bool>;
    let (adapter, check): (&str, Check) = match args {
        [name, event] if name == "muse-hook" && event == "pre-tool" => {
            ("muse-hook", |raw, current| {
                Some(known_read(raw)? && current())
            })
        }
        [name, event] if name == "grok-hook" && event == "pre-tool" => ("grok-hook", grok_read),
        [name, event] if name == "grok-hook" && event == "stop" => ("grok-hook", observe_only),
        [name] if name == "claude-continuation-hook" => {
            let adapter = "claude-continuation-hook";
            return bounded_callback(launcher, args, adapter, |raw| {
                claude_post_tool::observe(raw, |bash| {
                    if bash {
                        CallbackGuard::bash_post_ready(launcher)
                    } else {
                        CallbackGuard::root(launcher, adapter).is_some()
                    }
                })
            });
        }
        [name, event] if name == "claude-continuation-hook" && event == "session-start" => {
            ("claude-continuation-hook", |raw, current| {
                Some(compact_start(raw)? && current())
            })
        }
        _ => crate::exec_python(launcher, args),
    };
    // Decline on input before hashing. Check mutable state only after hashing.
    bounded_callback(launcher, args, adapter, |raw| {
        check(raw, &|| CallbackGuard::root(launcher, adapter).is_some())
    })
}

fn bounded_callback(
    launcher: &OsString,
    args: &[OsString],
    adapter: &str,
    check: impl FnOnce(&[u8]) -> Option<bool>,
) -> i32 {
    let mut stdin = io::stdin().lock();
    let mut prefix = Vec::new();
    if (&mut stdin)
        .take(MAX_INPUT as u64 + 1)
        .read_to_end(&mut prefix)
        .is_err()
    {
        // Never decide on, or forward, an incomplete callback.
        return 1;
    }
    if prefix.len() > MAX_INPUT || check(&prefix) != Some(true) {
        return CallbackReplay::python_reader(launcher, args, prefix.as_slice().chain(stdin));
    }
    if adapter == "claude-continuation-hook" {
        // Neither a compact start nor an observation prints a verdict.
        return 0;
    }
    // Preserve Muse's own approval prompt. An explicit allow would suppress it.
    let mut stdout = io::stdout().lock();
    i32::from(
        stdout
            .write_all(b"{}\n")
            .and_then(|_| stdout.flush())
            .is_err(),
    )
}

fn compact_start(raw: &[u8]) -> Option<bool> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    Some(
        payload.get("hook_event_name")?.as_str()? == "SessionStart"
            && payload.get("source")?.as_str()? == "compact",
    )
}

fn known_read(raw: &[u8]) -> Option<bool> {
    let text = std::str::from_utf8(raw).ok()?;
    // Defer integer conversions above Python's minimum configurable digit limit.
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    if payload.get("hook_event_name")?.as_str()? != "PreToolUse" {
        return None;
    }
    let name = payload.get("tool_name")?.as_str()?;
    Some(matches!(
        name.to_ascii_lowercase().as_str(),
        "read_file"
            | "read"
            | "search"
            | "search_files"
            | "glob"
            | "grep"
            | "subagent_status"
            | "subagent_read_result"
            | "subagent_wait"
            | "work_status"
            | "work_list"
    ))
}

fn grok_payload(raw: &[u8], camel: &str, snake: &str) -> Option<crate::python_json::Value> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    if payload.get("error").is_some() {
        return None;
    }
    for (key, expected) in [("hookEventName", camel), ("hook_event_name", snake)] {
        if let Some(value) = payload.get(key) {
            if value.as_str()? != expected {
                return None;
            }
        }
    }
    Some(payload)
}

fn grok_state_without_quota() -> Option<std::path::PathBuf> {
    let home = std::path::PathBuf::from(std::env::var_os("HOME")?);
    let state = home.join(".moru/grok-hook");
    crate::callback_state::LocalState::safe_path(&home, &state)?;
    absent(&state.join("rate-limit.json"))?;
    Some(state)
}

fn absent(path: &std::path::Path) -> Option<()> {
    matches!(path.symlink_metadata(), Err(e) if e.kind() == io::ErrorKind::NotFound).then_some(())
}

fn grok_read(raw: &[u8], sources_current: &dyn Fn() -> bool) -> Option<bool> {
    use crate::{callback_state::LocalState, runtime_identity::RuntimeIdentity};
    let payload = grok_payload(raw, "pre_tool_use", "PreToolUse")?;
    for (primary, alias) in [("toolName", "tool_name"), ("sessionId", "session_id")] {
        if let (Some(first), Some(second)) = (payload.get(primary), payload.get(alias)) {
            if first.as_str()? != second.as_str()? {
                return None;
            }
        }
    }
    let tool = payload
        .get("toolName")
        .or_else(|| payload.get("tool_name"))?
        .as_str()?;
    if !matches!(
        tool,
        "read_file" | "list_dir" | "grep" | "glob" | "Read" | "Grep" | "Glob"
    ) || !sources_current()
    {
        return None;
    }
    let state = grok_state_without_quota()?;
    let sid = match payload
        .get("sessionId")
        .or_else(|| payload.get("session_id"))
    {
        Some(value) => value.as_str()?.to_owned(),
        None => match std::env::var("GROK_SESSION_ID") {
            Ok(value) => value,
            Err(std::env::VarError::NotPresent) => return Some(true),
            Err(_) => return None,
        },
    };
    if sid.is_empty()
        || !sid
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.'))
    {
        return None;
    }
    if let Some(id) = RuntimeIdentity::hook_process("grok")? {
        let record = state.join("process").join(id);
        LocalState::safe_path(&state, &record)?;
        if LocalState::read(&record, 1024)? != sid {
            return None;
        }
    }
    absent(&state.join(format!("{sid}.pending")))?;
    Some(true)
}

fn observe_only(raw: &[u8], sources_current: &dyn Fn() -> bool) -> Option<bool> {
    let payload = grok_payload(raw, "stop", "Stop")?;
    let subagent = match payload.get("subagentType") {
        Some(value) => !value.as_str()?.is_empty(),
        None => false,
    };
    let reason = match payload.get("reason") {
        None => "end_turn",
        Some(reason) => reason.as_str()?,
    };
    match reason {
        "shutdown" | "channel_closed" => Some(sources_current()),
        "end_turn" if subagent => Some(sources_current()),
        "end_turn" if !payload.get("backgroundTasks")?.as_array()?.is_empty() => {
            if !sources_current() {
                return None;
            }
            grok_state_without_quota()?;
            Some(true)
        }
        _ => None,
    }
}

#[cfg(test)]
mod grok_tests {
    use super::{grok_read, observe_only};

    #[test]
    fn early_replay_never_hashes_and_positive_candidates_still_need_sources() {
        let unexpected = || panic!("hashed sources");
        assert_eq!(
            grok_read(br#"{"toolName":"write_file"}"#, &unexpected),
            None
        );
        assert_eq!(grok_read(br#"{"tool_name":"Bash"}"#, &unexpected), None);
        assert_eq!(observe_only(br#"{"reason":"end_turn"}"#, &unexpected), None);
        assert_eq!(grok_read(br#"{"toolName":"read_file"}"#, &|| false), None);
        assert_ne!(
            observe_only(br#"{"reason":"shutdown"}"#, &|| false),
            Some(true)
        );
    }

    #[test]
    fn conflicting_names_never_hide_a_governed_call() {
        for raw in [
            r#"{"toolName":"write_file","tool_name":"read_file"}"#,
            r#"{"toolName":"read_file","tool_name":"Bash"}"#,
            r#"{"toolName":"read_file","toolName":"hashline_edit"}"#,
            r#"{"toolName":"","tool_name":"run_terminal_command"}"#,
            r#"{"toolName":"read_file","sessionId":"","session_id":"other"}"#,
            r#"{"toolName":"unknown"}"#,
        ] {
            assert_eq!(grok_read(raw.as_bytes(), &|| true), None);
        }
    }
}
