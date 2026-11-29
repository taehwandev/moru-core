//! owner: ordinary path-claims launcher ingress for check, status and explicit record;
//! allowed imports: source guard, environment checks, path resolution, read owners and the existing edit-log append owner;
//! forbidden imports: claim mutations, shells, providers and network;
//! callers/tests: moru-hook path-claims check, status and record, native stable launcher tests;
//! verification: Python-free ordinary execution and pre-output compatibility fallback.
use crate::{
    completion_process::{live_web_edit_log::LiveWebEditLog, path_claim_scan::PathClaimScan},
    discovery_fs::DiscoveryFs,
    live_web_check_lookup::LiveWebCheckLookup,
    pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
};
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsString,
    io::{self, Write},
    path::Path,
};

pub(crate) struct PathClaimsCli;

impl PathClaimsCli {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> Option<i32> {
        if !PythonEncoding::utf8() {
            return None;
        }
        CallbackGuard::root(launcher, "path-claims")?;
        match args.get(1)?.to_str()? {
            "status" => {
                let output = Self::status(args)?;
                return Some(Self::write(0, &output));
            }
            "record" => return Self::record(args),
            "check" => {}
            _ => return None,
        }
        let request = Self::request(args)?;
        let response = LiveWebCheckLookup::probe(&request)?;
        let code = response.get("code")?.as_i64()? as i32;
        let output = response.get("output")?.as_str()?;
        Some(Self::write(code, output))
    }

    fn record(args: &[OsString]) -> Option<i32> {
        let mut words = args[2..].iter().map(|arg| arg.to_str()).peekable();
        let mut project = None;
        let mut holder = None;
        let mut files = Vec::new();
        while let Some(word) = words.next() {
            match word? {
                "--project" if project.is_none() => {
                    project = Some(words.next()??);
                }
                "--holder" if holder.is_none() => {
                    holder = Some(words.next()??);
                }
                "--files" if files.is_empty() => {
                    while let Some(file) =
                        words.next_if(|value| value.is_some_and(|name| !name.starts_with('-')))
                    {
                        files.push(file?);
                    }
                    if files.is_empty() {
                        return None;
                    }
                }
                _ => return None,
            }
        }
        let project = project.filter(|value| !value.starts_with('-'))?;
        if files.is_empty() || holder.is_some_and(|value| value.starts_with('-')) {
            return None;
        }
        let project = Self::project(project)?;
        let holder = Self::holder(holder)?;
        let result = LiveWebEditLog::record(&json!({
            "project": project.to_str()?,
            "entry": {"session": holder, "files": files},
        }))?;
        // A result may describe an append attempt. Never replay it through Python.
        Some(match result {
            Ok(receipt) => {
                if let Some(path) = receipt.get("outside").and_then(Value::as_str) {
                    let _ = writeln!(io::stderr().lock(), "outside the project: {path}");
                    1
                } else if let Some(line) = receipt.get("line").and_then(Value::as_str) {
                    Self::write(0, line)
                } else {
                    let _ = writeln!(
                        io::stderr().lock(),
                        "invalid native live-web edit append receipt"
                    );
                    1
                }
            }
            Err(_) => {
                let _ = writeln!(
                    io::stderr().lock(),
                    "native live-web edit record outcome could not be determined"
                );
                1
            }
        })
    }

    fn holder(explicit: Option<&str>) -> Option<String> {
        if let Some(holder) = explicit.filter(|value| !value.is_empty()) {
            return Some(holder.to_owned());
        }
        if let Some(holder) = env::var_os("MORU_SESSION_ID").filter(|value| !value.is_empty()) {
            return holder.into_string().ok();
        }
        Some(format!("pid:{}", unsafe { libc::getppid() }))
    }

    fn status(args: &[OsString]) -> Option<String> {
        let mut words = args[2..].iter();
        let mut project = None;
        let mut as_json = false;
        while let Some(word) = words.next() {
            match word.to_str()? {
                "--project" if project.is_none() => {
                    project = Some(
                        words
                            .next()?
                            .to_str()
                            .filter(|value| !value.starts_with('-'))?,
                    );
                }
                "--json" => as_json = true,
                _ => return None,
            }
        }
        let project = Self::project(project?)?;
        PathClaimScan::portable_status(project.to_str()?, as_json)
    }

    fn project(raw: &str) -> Option<std::path::PathBuf> {
        let path = DiscoveryFs::expand(Path::new(raw))?;
        DiscoveryFs::resolve_allow_missing(&path)
    }

    fn write(code: i32, output: &str) -> i32 {
        // After attempting output, never replay through the compatibility CLI.
        let mut stdout = io::stdout().lock();
        if writeln!(stdout, "{output}")
            .and_then(|_| stdout.flush())
            .is_ok()
        {
            code
        } else {
            1
        }
    }

    fn request(args: &[OsString]) -> Option<Value> {
        let args = args
            .iter()
            .map(|arg| arg.to_str())
            .collect::<Option<Vec<_>>>()?;
        let ["path-claims", "check", rest @ ..] = args.as_slice() else {
            return None;
        };
        let mut words = rest.iter().copied().peekable();
        let mut project = None;
        let mut since = None;
        let mut files = Vec::new();
        let mut json_output = false;
        while let Some(word) = words.next() {
            match word {
                "--project" if project.is_none() => {
                    project = Some(words.next().filter(|value| !value.starts_with('-'))?);
                }
                "--since" if since.is_none() => {
                    since = Some(words.next().filter(|value| !value.starts_with('-'))?);
                }
                "--files" if files.is_empty() => {
                    while let Some(file) = words.next_if(|value| !value.starts_with('-')) {
                        files.push(file);
                    }
                    if files.is_empty() {
                        return None;
                    }
                }
                "--json" => json_output = true,
                _ => return None,
            }
        }
        let project = Self::project(project?)?;
        Some(json!({
            "project": project.to_str()?,
            "files": files,
            "since": since,
            "report": {"files": files, "json": json_output},
        }))
    }
}
