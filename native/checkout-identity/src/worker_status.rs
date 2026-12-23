//! owner: completed background worker status; allowed imports: source guard, bounded reads, JSON, std;
//! forbidden imports: worker lifecycle, process probes, state writes and visible session access;
//! callers/tests: worker status CLI, test_agent_lab_worker, test_native_stable_launcher;
//! verification: ordered Python output bytes, unchanged receipts and active-worker deferral.
use crate::{
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::{FileRead, PythonInputFile},
    python_json::{Number, PythonJson, Value},
};
use std::{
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
    if action != "status"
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
    let mut output = completed(&home.join("bg").join(id), id)?;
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

fn completed(folder: &Path, id: &str) -> Option<String> {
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
    PythonJson::render(&Value::Object(row), false, false)
}
