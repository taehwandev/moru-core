//! owner: AGY Stop while waiting for a non-daemon task;
//! allowed imports: callback guards, Python JSON, serde_json, libc and std;
//! forbidden imports: Stop transitions, process marks, delivery or execution;
//! callers/tests: agy_hook_process, test_native_agy_stop and test_native_adapter_callbacks;
//! verification: two matching observations, no interpreter on wait, exact replay otherwise.
use crate::{
    pretool_guard::CallbackGuard,
    python_json::{PythonJson, Value},
    python_text::PythonText,
};
use std::{
    ffi::OsStr,
    fs::{File, OpenOptions},
    io::{Read, Seek, SeekFrom},
    os::unix::fs::{FileExt, OpenOptionsExt},
    path::Path,
};

const LIMIT: u64 = 4 * 1024 * 1024;
const RUNNING: &str = "Tool is running as a background task with task id:";

pub(super) fn quiet(launcher: &OsStr, raw: &[u8]) -> Option<()> {
    let text = std::str::from_utf8(raw).ok()?;
    let payload = PythonJson::parse_with_diagnostic(text, Some(640), None).ok()??;
    if !matches!(payload.get("error"), None | Some(Value::Null))
        || [
            "approval_pending",
            "waiting_for_approval",
            "interrupted",
            "user_interrupted",
        ]
        .iter()
        .any(|key| payload.get(key).is_some())
        || ["hookEventName", "hook_event_name"]
            .iter()
            .any(|k| payload.get(k).is_some_and(|v| v.as_str() != Some("Stop")))
    {
        return None;
    }
    let name = payload.get("transcriptPath")?.as_str()?;
    let path = Path::new(name);
    if !path.is_absolute()
        || name.trim_matches(PythonText::whitespace) != name
        || path.extension()? != "jsonl"
        || path.canonicalize().ok()?.as_os_str() != path.as_os_str()
    {
        return None;
    }
    // _stop_verdict checks for a wait before entering the Stop gate. stop
    // checks again before releasing the process mark. Neither takes a lock.
    // Reject ordinary stops before paying for the full source snapshot.
    let first = transcript_window(path)?;
    let mut lines = first.1.as_slice();
    if first.0 != 0 {
        // Python always drops the first line after a nonzero seek. Cut
        // before decoding because the seek can split a UTF-8 character.
        let newline = lines.iter().position(|&b| b == b'\n')?;
        lines = &lines[newline + 1..];
    }
    waiting(std::str::from_utf8(lines).ok()?)?;
    CallbackGuard::root(launcher, "agy-hook")?;
    (transcript_window(path)? == first).then_some(())
}

// Compare the offset and every byte, including the discarded prefix.
// Each observation must reach EOF at the size used to choose the window.
fn transcript_window(path: &Path) -> Option<(u64, Vec<u8>)> {
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let metadata = file.metadata().ok()?;
    if !metadata.is_file() {
        return None;
    }
    let offset = metadata.len().saturating_sub(LIMIT);
    if offset != 0 {
        possible_wait(&file, metadata.len())?;
        file.seek(SeekFrom::Start(offset)).ok()?;
    }
    let length = metadata.len() - offset;
    let mut bytes = Vec::with_capacity(length as usize + 1);
    (file.take(length + 1).read_to_end(&mut bytes).ok()? as u64 == length)
        .then_some((offset, bytes))
}

// A large transcript is usually an ordinary Stop. Reject only when the
// suffix contains both final lines in full and neither can be a wait.
fn possible_wait(file: &File, size: u64) -> Option<()> {
    let mut suffix = [0; 16384];
    let offset = size.checked_sub(suffix.len() as u64)?;
    file.read_exact_at(&mut suffix, offset).ok()?;
    let text = String::from_utf8_lossy(&suffix);
    let mut lines = text.lines().rev();
    for _ in 0..2 {
        if lines.next().is_none_or(|line| line.contains(RUNNING)) {
            return Some(());
        }
    }
    lines.next().is_none().then_some(())
}

fn waiting(text: &str) -> Option<()> {
    // Only prove a final running result, optionally followed by the model's
    // empty turn. No later system message, cancellation or restart can have
    // settled it. Decline revisions instead of guessing latest-step order.
    if !text
        .lines()
        .rev()
        .take(2)
        .any(|line| line.contains(RUNNING))
        || text.contains(['\r', '\u{85}', '\u{2028}', '\u{2029}'])
    {
        return None;
    }
    let mut previous = None;
    let mut foreground = false;
    let mut running = false;
    for line in text.lines() {
        let step: serde_json::Value = serde_json::from_str(line).ok()?;
        let index = step.get("step_index")?.as_u64()?;
        if previous.is_some_and(|last| last >= index) {
            return None;
        }
        previous = Some(index);
        if step["type"] == "PLANNER_RESPONSE" {
            let calls = match step.get("tool_calls") {
                None | Some(serde_json::Value::Null) => &[][..],
                Some(value) => value.as_array()?.as_slice(),
            };
            // No daemon anywhere in this batch means no positional
            // ambiguity, even when several results arrive together.
            foreground = !calls.is_empty() && calls.iter().all(non_daemon);
            running &= calls.is_empty();
        } else {
            running = foreground
                && step["type"] == "GENERIC"
                && matches!(step["source"].as_str(), Some("MODEL" | "TOOL_RESULT"))
                && matches!(step["status"].as_str(), Some("RUNNING" | "ACTIVE"))
                && step["content"].as_str()?.split('\n').any(|line| {
                    line.strip_prefix(RUNNING)
                        .is_some_and(|id| !id.trim_matches(PythonText::whitespace).is_empty())
                });
        }
    }
    running.then_some(())
}

fn non_daemon(call: &serde_json::Value) -> bool {
    // _call_is_daemon can only mark run_command as a daemon. Keep the
    // strict args and flag shape for all tools, even in mixed batches.
    call["name"].as_str().is_some_and(|name| {
        !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    }) && call["args"].is_object()
        && call["args"]
            .get("IsDaemon")
            .is_none_or(|flag| flag == false)
}

#[cfg(test)]
mod tests {
    use super::{waiting, RUNNING};

    #[test]
    fn only_unambiguous_running_tasks_survive_the_final_model_step() {
        let plan = r#"{"step_index":1,"type":"PLANNER_RESPONSE","tool_calls":[{"name":"run_command","args":{"IsDaemon":false}}]}"#;
        let result = serde_json::json!({
            "step_index": 2, "type": "GENERIC", "source": "TOOL_RESULT",
            "status": "ACTIVE", "content": format!("{RUNNING} task-2"),
        });
        let text = format!("{plan}\n{result}\n");
        assert!(waiting(&text).is_some());
        assert!(waiting(&format!(
            "{text}{{\"step_index\":3,\"type\":\"PLANNER_RESPONSE\"}}"
        ))
        .is_some());
        for other in [
            text.replace("false", r#""true""#),
            text.replace("ACTIVE", "DONE"),
            text.replace("task-2", " "),
            text.replace("TOOL_RESULT", "SYSTEM_SDK"),
            text.replace('\n', "\u{2028}"),
            format!("{text}{result}"),
            format!("{text}{{\"step_index\":3,\"type\":\"SYSTEM_MESSAGE\"}}"),
        ] {
            assert!(waiting(&other).is_none());
        }
    }
}
