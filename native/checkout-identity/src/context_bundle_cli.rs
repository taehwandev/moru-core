//! owner: Installed context-bundle ingress; allowed imports: existing compiler, guards, date and JSON helpers;
//! forbidden imports: workflow writes, worker dispatch and network;
//! callers/tests: stable launcher and test_agent_context_bundle; verification: CLI and bundle parity.
use super::{context_bundle_compile::compile, memory_local_date::local_date};
use crate::{
    memory_json::MemoryJson,
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
    python_input_file::PythonInputFile,
    python_json::{PythonJson, Value as PyValue},
    python_text::PythonText,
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
    let mut result = compile(&payload)?;
    let output = render_bundle(result.get_mut("bundle")?.take())?;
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

fn render_bundle(bundle: Value) -> Option<String> {
    // Keep the original compact UTF-8 cap, without retaining a serialized copy.
    if !MemoryJson::projection_fits(&bundle) {
        return None;
    }
    PythonJson::render(&PyValue::from(bundle), true, false)
}

fn bundle_option(flag: &str) -> Option<&'static str> {
    if !flag.starts_with("--") || flag.len() == 2 {
        return None;
    }
    let mut matches = [
        "--project",
        "--route",
        "--required-doc",
        "--query",
        "--worker-id",
    ]
    .into_iter()
    .filter(|option| option.starts_with(flag));
    let name = matches.next()?;
    matches.next().is_none().then_some(name)
}

fn cli_payload(args: &[OsString], today: &str) -> Option<Value> {
    // Leave ambiguous abbreviations, help and diagnostics to argparse.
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
                if !PythonText::ordinary_option_value(value) {
                    return None;
                }
                (flag, value)
            }
        };
        if value.len() > 512 {
            return None;
        }
        match bundle_option(flag)? {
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
    // Path.resolve(strict=False) keeps the spelling of missing components.
    let path = crate::discovery_fs::DiscoveryFs::resolve_allow_missing(&project)?;
    if PythonInputFile::through_descriptor(&path) {
        return None;
    }
    path.to_str().map(str::to_owned)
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
    fn compact_projection_keeps_python_numbers_order_and_size_limits() {
        let bundle = json!({"z":[-0.0, 1.0, 1e-7, u64::MAX], "a":"문서\n"});
        let reference = PythonJson::parse(&bundle.to_string()).unwrap();
        assert_eq!(
            render_bundle(bundle),
            PythonJson::render(&reference, true, false)
        );
        let space = crate::memory_json::PROJECTION_BYTES - 2;
        assert!(render_bundle(json!("x".repeat(space))).is_some());
        assert!(render_bundle(json!("x".repeat(space + 1))).is_none());
    }

    #[test]
    fn unique_options_preserve_repeated_values_and_negative_literals() {
        let args = arguments(&[
            "--p", ".", "--re=a", "--req", "a", "--ro", "feature", "--q", "-.5", "--w", "-",
        ]);
        let actual = cli_payload(&args, "2026-12-24").unwrap();
        assert_eq!(actual["required_docs"], json!(["a", "a"]));
        assert_eq!(actual["route"], "feature");
        assert_eq!(actual["query"], "-.5");
        assert_eq!(actual["worker_id"], "-");
    }

    #[cfg(unix)]
    #[test]
    fn project_resolution_preserves_missing_suffix_without_writes() {
        use std::fs;
        use std::os::unix::fs::symlink;
        let root = env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-context-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        symlink(".", root.join("alias")).unwrap();
        symlink("cycle", root.join("cycle")).unwrap();
        symlink("/dev/fd", root.join("descriptor")).unwrap();
        let project = root.join("alias/missing/../새프로젝트");
        assert_eq!(
            resolved_project(project.to_str().unwrap()).as_deref(),
            root.join("새프로젝트").to_str()
        );
        assert!(!root.join("missing").exists());
        assert!(!root.join("새프로젝트").exists());
        assert!(resolved_project(root.join("cycle").to_str().unwrap()).is_none());
        assert!(resolved_project(root.join("descriptor/99").to_str().unwrap()).is_none());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn diagnostics_and_unordinary_paths_keep_the_original_launcher() {
        for args in [
            &["--help"][..],
            &["--pro", ".", "--r=ambiguous"],
            &["--project=.", "--=ambiguous"],
            &["--project=.", "--q", "-not-a-number"],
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
