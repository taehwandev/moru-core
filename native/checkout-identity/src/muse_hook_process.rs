//! owner: Muse pre-tool read callbacks; allowed imports: callback guard, replay, PythonJson, std;
//! forbidden imports: tool execution, policy writers and session state;
//! callers/tests: stable launcher muse-hook, test_muse_setup, test_native_doc_transcript;
//! verification: empty verdict bytes for known reads and exact replay for all other inputs.
use crate::{
    callback_replay::CallbackReplay, pretool_guard::CallbackGuard, python_json::PythonJson,
};
use std::{
    ffi::OsString,
    io::{self, Read, Write},
};

const MAX_INPUT: usize = 128 * 1024;

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
    if !matches!(args, [_, event] if event == "pre-tool")
        || CallbackGuard::root(launcher, "muse-hook").is_none()
    {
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
    if prefix.len() > MAX_INPUT || known_read(&prefix) != Some(true) {
        return CallbackReplay::python_reader(launcher, args, prefix.as_slice().chain(stdin));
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
        "read_file" | "read" | "search" | "search_files" | "glob" | "grep"
    ))
}
