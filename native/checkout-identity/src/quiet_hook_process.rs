//! owner: quiet Muse, Grok and Claude callbacks; allowed imports: callback guard, replay, PythonJson, Claude post observer, std;
//! forbidden imports: tool execution and policy writers;
//! callers/tests: stable launcher, test_grok_hook_adapter, test_muse_setup, test_native_doc_transcript, test_native_claude_post;
//! verification: silent Claude observations, empty read verdicts and exact replay.
#[path = "claude_post_tool.rs"]
mod claude_post_tool;
use crate::{
    callback_replay::CallbackReplay, pretool_guard::CallbackGuard, python_json::PythonJson,
};
use std::{
    ffi::OsString,
    io::{self, Read, Write},
};

const MAX_INPUT: usize = 128 * 1024;

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
    let (adapter, check): (&str, fn(&[u8]) -> Option<bool>) = match args {
        [name, event] if name == "muse-hook" && event == "pre-tool" => ("muse-hook", known_read),
        [name, event] if name == "grok-hook" && event == "stop" => ("grok-hook", observe_only),
        [name] if name == "claude-continuation-hook" => {
            ("claude-continuation-hook", claude_post_tool::observe)
        }
        [name, event] if name == "claude-continuation-hook" && event == "session-start" => {
            ("claude-continuation-hook", compact_start)
        }
        _ => crate::exec_python(launcher, args),
    };
    if CallbackGuard::root(launcher, adapter).is_none() {
        crate::exec_python(launcher, args)
    }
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

fn observe_only(raw: &[u8]) -> Option<bool> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    if payload.get("error").is_some() {
        return None;
    }
    for (key, expected) in [("hookEventName", "stop"), ("hook_event_name", "Stop")] {
        if let Some(value) = payload.get(key) {
            if value.as_str()? != expected {
                return None;
            }
        }
    }
    let subagent = match payload.get("subagentType") {
        Some(value) => !value.as_str()?.is_empty(),
        None => false,
    };
    // Even with backgroundTasks, a top-level end_turn may clear a quota marker.
    match payload.get("reason") {
        None => Some(subagent),
        Some(reason) => match reason.as_str()? {
            "shutdown" | "channel_closed" => Some(true),
            "end_turn" => Some(subagent),
            _ => None,
        },
    }
}
