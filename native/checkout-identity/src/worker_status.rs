//! owner: completed background worker status; allowed imports: source guard, bounded reads, JSON, std;
//! forbidden imports: worker lifecycle, process probes, state writes and visible session access;
//! callers/tests: worker status and wait CLI, test_agent_lab_worker, test_native_stable_launcher;
//! verification: ordered Python output bytes, unchanged receipts and active-worker deferral.
use crate::{
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Number, PythonJson, Value},
};
use std::{
    collections::BTreeSet,
    env,
    ffi::OsString,
    io::{self, Write},
    path::{Path, PathBuf},
};

pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> Option<i32> {
    let [action, flag, id] = args else {
        return None;
    };
    let id = id.to_str()?;
    let suffix = id.strip_prefix("bgw-")?;
    if (action != "status" && action != "wait")
        || flag != "--run"
        || suffix.len() != 12
        || !suffix
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    {
        return None;
    }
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
    let mut output = if action == "wait" {
        wait_answer(&row)?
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
    let result = parse(&read(&folder.join("final.json"))?)?;
    let answer = result.get("answer")?.as_str()?;
    // A resumed turn replaces status before deleting or replacing the previous final.
    if read(&status)? != before {
        return None;
    }
    row.insert("reply".into(), Value::String(answer.to_owned()));
    Some(Value::Object(row))
}

fn wait_answer(row: &Value) -> Option<String> {
    // Failed turns use the Python CLI's stderr and exit code, never the stored reply.
    if row.get("state")?.as_str()? != "done" {
        return None;
    }
    let mut answer = row.get("reply")?.as_str()?;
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
