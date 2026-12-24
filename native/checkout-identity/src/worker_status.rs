//! owner: completed worker reports; allowed imports: launcher lookup, source guard, bounded reads, JSON, std;
//! forbidden imports: worker lifecycle, process probes, state writes and visible session access;
//! callers/tests: worker status, wait and open CLI, test_agent_lab_worker, test_native_stable_launcher;
//! verification: ordered Python output bytes, unchanged receipts and active-worker deferral.
use crate::{
    completion_process::managed_worker_launcher,
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Number, Object, PythonJson, Value},
    python_text::PythonText,
};
use serde_json::json;
use std::{
    collections::BTreeSet,
    env,
    ffi::OsString,
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
};

fn query(args: &[OsString]) -> Option<(&str, &str)> {
    let (action, options) = args.split_first()?;
    let action = action.to_str()?;
    let (id, rest) = match options {
        [flag, value, rest @ ..] if flag == "--run" => (value.to_str()?, rest),
        [inline, rest @ ..] => (inline.to_str()?.strip_prefix("--run=")?, rest),
        _ => return None,
    };
    let suffix = id.strip_prefix("bgw-")?;
    if !matches!(action, "status" | "wait" | "open")
        || suffix.len() != 12
        || !suffix
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    {
        return None;
    }
    if !rest.is_empty() {
        // Only a positive wait reaches Python's first terminal receipt read.
        // Active records still replay with the original timeout.
        let timeout = match rest {
            [flag, value] if flag == "--timeout" => value.to_str()?,
            [inline] => inline.to_str()?.strip_prefix("--timeout=")?,
            _ => return None,
        };
        if action != "wait"
            || !(1..=4).contains(&timeout.len())
            || timeout.starts_with('0')
            || !timeout.bytes().all(|b| b.is_ascii_digit())
        {
            return None;
        }
    }
    Some((action, id))
}

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> Option<i32> {
    let (action, id) = query(args)?;
    CallbackGuard::root(launcher, "worker")?;
    if !PythonEncoding::utf8() {
        return None;
    }
    let home = match env::var_os("MORU_LAB_WORKER_HOME") {
        Some(value) if !value.is_empty() => PathBuf::from(value.to_str()?),
        _ => PathBuf::from(env::var("HOME").ok()?).join(".moru/lab-workers"),
    };
    if !home.is_absolute() {
        return None;
    }
    let row = completed(&home.join("bg").join(id), id)?;
    if action == "wait" && row.get("state")?.as_str()? == "failed" {
        // Python reports only the failure summary, never an answer or denial notice.
        let summary = row.get("summary")?.as_str().filter(|s| !s.is_empty())?;
        let mut stderr = io::stderr().lock();
        let _ = writeln!(stderr, "moru-hook worker: {summary}").and_then(|_| stderr.flush());
        return Some(1);
    }
    let mut output = if action == "wait" {
        wait_answer(&row)?
    } else if action == "open" {
        open_report(&row)?
    } else {
        PythonJson::render(&row, false, false)?
    };
    output.push('\n');
    let mut stdout = io::stdout().lock();
    Some(i32::from(
        stdout
            .write_all(output.as_bytes())
            .and_then(|_| stdout.flush())
            .is_err(),
    ))
}

fn env_text(key: &str) -> Option<String> {
    env::var_os(key).unwrap_or_default().into_string().ok()
}

fn worker_launcher_available(explicit: &str, home: &str, path: &str) -> Option<bool> {
    let found =
        managed_worker_launcher(&json!({"explicit": explicit, "home": home, "path": path}))?;
    if found.get("launcher")?.is_string() {
        return Some(true);
    }
    // shutil.which can also accept executable special files. Never infer a raw
    // resume command from a negative regular-file lookup in that case.
    if !path.is_empty() {
        for directory in env::split_paths(path) {
            match fs::metadata(directory.join("moru")) {
                Ok(meta) if meta.is_file() || meta.is_dir() => {}
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                _ => return None,
            }
        }
    }
    Some(false)
}

fn resume_option(runtime: &str) -> Option<&'static str> {
    match runtime {
        "claude" | "grok" => Some("--resume"),
        "codex" => Some("resume"),
        "agy" => Some("--conversation"),
        _ => None,
    }
}

fn open_report(row: &Value) -> Option<String> {
    let runtime = row.get("runtime")?.as_str()?;
    let option = resume_option(runtime)?;
    let cid = row
        .get("conversationId")
        .filter(|value| PythonJson::truthy(value))
        .or_else(|| row.get("sessionId"))
        .unwrap_or(&Value::Null);
    let (command, note) = if PythonJson::truthy(cid) {
        let id = cid.as_str()?;
        if id.chars().any(char::is_control) {
            return None;
        }
        // Python shlex.quote leaves only its ASCII safe set unquoted.
        let quoted = if id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
        {
            id.to_owned()
        } else {
            format!("'{}'", id.replace('\'', "'\"'\"'"))
        };
        let managed = worker_launcher_available(
            env_text("MORU_CLI_BIN")?.trim_matches(PythonText::whitespace),
            &env_text("HOME")?,
            &env_text("PATH")?,
        )?;
        let prefix = if managed {
            format!("moru {runtime} --")
        } else {
            runtime.to_owned()
        };
        (
            Value::String(format!("{prefix} {option} {quoted}")),
            "moru-ade task run does not yet support --resume <conversation-id>; \
             run resumeCommand in a terminal in folder to continue this conversation visibly.",
        )
    } else {
        (
            Value::Null,
            "No conversationId recorded yet; wait for the worker to initialize.",
        )
    };
    let mut report = Object::new();
    report.insert("runId".into(), row.get("runId")?.clone());
    report.insert("runtime".into(), Value::String(runtime.into()));
    report.insert("conversationId".into(), cid.clone());
    report.insert(
        "folder".into(),
        row.get("folder").cloned().unwrap_or(Value::Null),
    );
    report.insert("state".into(), row.get("state")?.clone());
    report.insert("resumeCommand".into(), command);
    report.insert("openedInApp".into(), Value::Bool(false));
    report.insert("note".into(), Value::String(note.into()));
    PythonJson::render(&Value::Object(report), false, false)
}

fn read(path: &Path) -> Option<Vec<u8>> {
    match PythonInputFile::read(path.as_os_str(), 1 << 20, false)? {
        FileRead::Bytes(bytes) => Some(bytes),
        _ => None,
    }
}

fn parse(bytes: &[u8]) -> Option<Value> {
    let text = std::str::from_utf8(bytes).ok()?;
    PythonJson::parse_with_diagnostic(text, Some(640), None).ok()?
}

// Python records a null PID when the runner itself cannot start. If the
// runtime cannot launch, the runner has already written its own PID.
fn launch_failure(row: &Object, summary: &str) -> Option<()> {
    if !matches!(row.get("turn")?, Value::Number(Number::Integer(n)) if n.parse::<u64>().ok()? > 0)
    {
        return None;
    }
    match row.get("pid")? {
        Value::Null if summary == "Unable to start background worker runner" => Some(()),
        Value::Number(Number::Integer(pid)) if pid.parse::<i32>().ok()? > 0 => {
            let runtime = row.get("runtime")?.as_str()?;
            resume_option(runtime)?;
            let error = summary
                .strip_prefix("Unable to start ")?
                .strip_prefix(runtime)?
                .strip_prefix(": ")?;
            (!error.trim_matches(PythonText::whitespace).is_empty()).then_some(())
        }
        _ => None,
    }
}

// A runtime that exited without an answer leaves the runner's PID, launcher
// and denial list. Its summary is clipped stderr or the exit-code message.
fn exit_failure(row: &Object, summary: &str, step: &str) -> Option<()> {
    resume_option(row.get("runtime")?.as_str()?)?;
    if !matches!(row.get("turn")?, Value::Number(Number::Integer(n)) if n.parse::<u64>().ok()? > 0)
        || !matches!(row.get("pid")?, Value::Number(Number::Integer(n)) if n.parse::<i32>().ok()? > 0)
        || row.contains_key("hint")
        || summary.starts_with("Unable to start ")
    {
        return None;
    }
    match row.get("launcher")? {
        Value::Null => {}
        Value::String(path) if Path::new(path).is_absolute() => {}
        _ => return None,
    }
    match (row.get("conversationId")?, row.get("sessionId")?) {
        (Value::Null, Value::Null) => {}
        (Value::String(id), Value::String(session)) if !id.is_empty() && id == session => {}
        _ => return None,
    }
    let denials = row.get("denials")?.as_array()?;
    if denials.len() > 20 || !denials.iter().all(Value::is_object) {
        return None;
    }

    // bg_worker_protocol.clip collapses Python whitespace before slicing by
    // Unicode code point. Both the summary and its shorter step must match.
    let length = summary.chars().count();
    if !(1..=500).contains(&length)
        || summary.trim_matches(PythonText::whitespace) != summary
        || summary.contains("  ")
        || summary
            .chars()
            .any(|c| c != ' ' && PythonText::whitespace(c))
    {
        return None;
    }
    if length <= 120 {
        return (step == summary).then_some(());
    }
    summary
        .chars()
        .take(117)
        .chain("...".chars())
        .eq(step.chars())
        .then_some(())
}

#[test]
fn runtime_exit_matches_python_clip_boundaries_in_code_points() {
    let record = Value::from(json!({
        "runtime":"claude","pid":4,"turn":2,"launcher":null,"denials":[],
        "conversationId":"session","sessionId":"session"
    }));
    let row = record.as_object().unwrap();
    let short = "🧪".repeat(120);
    let clipped = format!("{}...", "🧪".repeat(117));
    assert!(exit_failure(row, &short, &short).is_some());
    assert!(exit_failure(row, &short, &clipped).is_none());
    assert!(exit_failure(row, &"🧪".repeat(121), &clipped).is_some());
    assert!(exit_failure(row, &"🧪".repeat(500), &clipped).is_some());
    assert!(exit_failure(row, &"🧪".repeat(501), &clipped).is_none());
    for malformed in [
        "",
        " x",
        "x ",
        "x  y",
        "x\u{1c}y",
        "Unable to start codex: x",
    ] {
        assert!(exit_failure(row, malformed, malformed).is_none());
    }
}

fn completed(folder: &Path, id: &str) -> Option<Value> {
    let status = folder.join("status.json");
    let before = read(&status)?;
    let Value::Object(mut row) = parse(&before)? else {
        return None;
    };
    // Active records may require Python's dead-process repair, even on a status lookup.
    if !matches!(row.get("schema")?, Value::Number(Number::Integer(n)) if n == "1")
        || row.get("runId")?.as_str()? != id
        || row.get("mode")?.as_str()? != "background"
        || !matches!(row.get("state")?.as_str()?, "done" | "failed")
    {
        return None;
    }
    let final_path = folder.join("final.json");
    let absent = || matches!(fs::symlink_metadata(&final_path), Err(e) if e.kind() == io::ErrorKind::NotFound);
    let failed = row.get("state")?.as_str()? == "failed";
    if absent() {
        // Accept only known terminal records for turns with no answer.
        let summary = row.get("summary")?.as_str()?;
        let step = row.get("lastStep")?.as_str()?;
        if failed {
            if step == "Failed to start" {
                launch_failure(&row, summary)?;
            } else {
                exit_failure(&row, summary, step)?;
            }
        } else if summary != "Finished" || step != "Finished" {
            return None;
        }
        let finished = row.get("finishedAt")?.as_str()?;
        if finished.trim().is_empty()
            || row.get("updatedAt")?.as_str()? != finished
            || row.contains_key("reply")
            || read(&status)? != before
            || !absent()
        {
            return None;
        }
        return Some(Value::Object(row));
    }
    // A launch failure cannot have produced a final for this turn.
    if failed
        && (row
            .get("summary")
            .and_then(Value::as_str)
            .is_some_and(|s| s.starts_with("Unable to start "))
            || row.get("lastStep").and_then(Value::as_str) == Some("Failed to start"))
    {
        return None;
    }
    let result = parse(&read(&final_path)?)?;
    let answer = result.get("answer")?.as_str()?;
    // A resumed turn replaces status before deleting or replacing the previous final.
    if read(&status)? != before {
        return None;
    }
    row.insert("reply".into(), Value::String(answer.to_owned()));
    Some(Value::Object(row))
}

fn wait_answer(row: &Value) -> Option<String> {
    if row.get("state")?.as_str()? != "done" {
        return None;
    }
    let mut answer = match row.get("reply") {
        Some(reply) => reply.as_str()?,
        None => "",
    };
    if answer.is_empty() {
        answer = match row.get("summary") {
            Some(value) if PythonJson::truthy(value) => value.as_str()?,
            _ => "",
        };
    }
    let denials = match row.get("denials") {
        Some(Value::Array(items)) if !items.is_empty() => items,
        None | Some(Value::Array(_)) => return Some(answer.to_owned()),
        _ => return None,
    };
    // Match bg_worker._with_denials: report sorted unique names, never tool inputs.
    let mut names = BTreeSet::new();
    for item in denials.iter().filter_map(Value::as_object) {
        names.insert(match item.get("tool_name") {
            Some(value) if PythonJson::truthy(value) => value.as_str()?,
            _ => "?",
        });
    }
    let names = names.into_iter().collect::<Vec<_>>().join(", ");
    Some(format!(
        "{answer}\n\n[moru-hook worker] Permission was refused in the background for: {names}. \
         Approve it and `send` a follow-up, or rerun the worker with --visible."
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_worker_queries_with_bounded_positive_waits() {
        let id = "bgw-012345abcdef";
        let inline = format!("--run={id}");
        for action in ["status", "open", "wait"] {
            for base in [vec![action, "--run", id], vec![action, &inline]] {
                let args: Vec<_> = base.into_iter().map(OsString::from).collect();
                assert_eq!(query(&args), Some((action, id)));
                for tail in [
                    vec!["--timeout", "60"],
                    vec!["--timeout=1"],
                    vec!["--timeout=9999"],
                ] {
                    let mut full = args.clone();
                    full.extend(tail.into_iter().map(OsString::from));
                    assert_eq!(query(&full), (action == "wait").then_some((action, id)));
                }
            }
        }
        for tail in [
            vec!["--timeout=0"],
            vec!["--timeout", "-1"],
            vec!["--timeout=1.0"],
            vec!["--timeout=01"],
            vec!["--timeout=10000"],
            vec!["--timeout="],
            vec!["--timeout=1", "--timeout=2"],
            vec!["--run", id],
            vec!["extra"],
        ] {
            let mut args = vec![OsString::from("wait"), OsString::from(&inline)];
            args.extend(tail.into_iter().map(OsString::from));
            assert!(query(&args).is_none());
        }
    }
}
