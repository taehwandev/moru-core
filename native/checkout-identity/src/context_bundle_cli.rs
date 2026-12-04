//! owner: Installed context-bundle ingress; allowed imports: existing compiler, guards, date and JSON helpers;
//! forbidden imports: workflow writes, worker dispatch and network;
//! callers/tests: stable launcher and test_agent_context_bundle; verification: CLI and bundle parity.
use super::{context_bundle_compile::compile, memory_local_date::local_date};
use crate::{
    pretool_guard::CallbackGuard, python_encoding::PythonEncoding,
    python_input_file::PythonInputFile, python_json::PythonJson,
};
use serde_json::{json, Value};
use std::{
    env,
    ffi::{OsStr, OsString},
    io::{self, Write},
};

pub(crate) fn run_cli(launcher: &OsStr, args: &[OsString]) -> Option<i32> {
    if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|mode| mode != "auto" && mode != "rust")
        || !PythonEncoding::utf8()
    {
        return None;
    }
    let today = local_date()?;
    let mut payload = cli_payload(args, &today)?;
    CallbackGuard::root(launcher, "context-bundle")?;
    let project = resolved_project(payload["path"].as_str()?)?;
    payload["path"] = Value::String(project);
    let result = compile(&payload)?;
    let bundle = result.get("bundle")?.to_string();
    // Leave oversized replies on the compatibility path, like the private probe.
    if bundle.len() > 1024 * 1024 - 64 {
        return None;
    }
    let output = PythonJson::render(&PythonJson::parse(&bundle)?, true, false)?;
    if local_date()? != today {
        return None;
    }
    let mut stdout = io::stdout().lock();
    Some(i32::from(
        writeln!(stdout, "{output}")
            .and_then(|()| stdout.flush())
            .is_err(),
    ))
}

fn cli_payload(args: &[OsString], today: &str) -> Option<Value> {
    // Leave optional-argument abbreviations, help and diagnostics to argparse.
    if args.len() > 256 {
        return None;
    }
    let mut args = args.iter();
    let (mut project, mut route, mut query, mut worker_id) = (None, "small-change", "", None);
    let mut required_docs = Vec::new();
    while let Some(arg) = args.next() {
        let flag = arg.to_str()?;
        let (flag, value) = match flag.split_once('=') {
            Some(pair) => pair,
            None => {
                let value = args.next()?.to_str()?;
                if value.starts_with('-') {
                    return None;
                }
                (flag, value)
            }
        };
        if value.len() > 512 {
            return None;
        }
        match flag {
            "--project" => project = Some(value),
            "--route" => route = value,
            "--required-doc" => required_docs.push(value),
            "--query" => query = value,
            "--worker-id" => worker_id = Some(value),
            _ => return None,
        }
    }
    Some(json!({
        "path": project?,
        "route": route,
        "query": query,
        "worker_id": worker_id,
        "required_docs": required_docs,
        "today": today,
    }))
}

fn resolved_project(project: &str) -> Option<String> {
    if project.is_empty() {
        return None;
    }
    let project = env::current_dir().ok()?.join(project);
    if PythonInputFile::through_descriptor(&project) {
        return None;
    }
    project.canonicalize().ok()?.to_str().map(str::to_owned)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arguments(values: &[&str]) -> Vec<OsString> {
        values.iter().copied().map(OsString::from).collect()
    }

    #[test]
    fn cli_keeps_argparse_defaults_repeat_order_and_literal_values() {
        let args = arguments(&[
            "--project",
            ".",
            "--required-doc",
            "first",
            "--required-doc=second",
            "--route=release",
            "--worker-id=w",
            "--query=--literal",
        ]);
        assert_eq!(
            cli_payload(&args, "2026-01-01").unwrap(),
            json!({
                "path": ".", "route": "release", "query": "--literal", "worker_id": "w",
                "required_docs": ["first", "second"], "today": "2026-01-01",
            })
        );
        let defaults = cli_payload(&arguments(&["--project=."]), "2026-01-01").unwrap();
        assert_eq!(defaults["route"], "small-change");
        assert_eq!(defaults["query"], "");
        assert!(defaults["worker_id"].is_null());
    }

    #[test]
    fn diagnostics_and_unordinary_paths_keep_the_original_launcher() {
        for args in [
            &["--help"][..],
            &["--pro", "."],
            &["--project", "--help"],
            &["--project", ".", "--query"],
            &["--query=cache"],
        ] {
            assert!(cli_payload(&arguments(args), "2026-01-01").is_none());
        }
        assert!(resolved_project("").is_none());
        assert!(resolved_project("/dev/fd").is_none());
    }
}
