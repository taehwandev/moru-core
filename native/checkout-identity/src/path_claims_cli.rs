//! owner: ordinary path-claims check and read-only status launcher ingress;
//! allowed imports: source guard, environment checks, path resolution and read owners;
//! forbidden imports: claim mutations, shells, providers and network;
//! callers/tests: moru-hook path-claims check and status, native stable launcher tests;
//! verification: Python-free ordinary execution and pre-output compatibility fallback.
use crate::{
    completion_process::path_claim_scan::PathClaimScan, discovery_fs::DiscoveryFs,
    live_web_check_lookup::LiveWebCheckLookup, pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
};
use serde_json::{json, Value};
use std::{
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
        if args.get(1).is_some_and(|command| command == "status") {
            let output = Self::status(args)?;
            return Some(Self::write(0, &output));
        }
        let request = Self::request(args)?;
        let response = LiveWebCheckLookup::probe(&request)?;
        let code = response.get("code")?.as_i64()? as i32;
        let output = response.get("output")?.as_str()?;
        Some(Self::write(code, output))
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
