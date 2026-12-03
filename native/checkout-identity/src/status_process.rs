//! Native basic status ingress; unsupported/uncertain paths exec the Python owner.
//! Owner: prepared status dispatch. Allowed: source guard, status state/snapshot, std.
//! Forbidden: state initialization, lifecycle policy and external work.
//! Callers/tests: native launcher; generated native status and consumer tests.
//! Verification: canonical output and lock/contention/source/CLI fallback parity.
use crate::{
    pretool_guard::CallbackGuard, status_snapshot::StatusSnapshot, status_state::StatusState,
    status_trend_cli::StatusOptions,
};
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsString,
    io::Write,
    path::{Path, PathBuf},
};

pub(crate) struct StatusProcess;

impl StatusProcess {
    pub(crate) fn active_runs(payload: &Value) -> Option<Value> {
        let path = Path::new(payload.get("project")?.as_str()?);
        if !path.is_absolute() || !path.is_dir() || path.canonicalize().ok()? != path {
            return None;
        }
        let values = StatusState::read(path)?;
        Some(json!({"active_runs": StatusSnapshot::active_runs(&values)?}))
    }

    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let args_only = &args[1..];
        let text = if matches!(args_only, [flag] if flag == "--help" || flag == "-h") {
            StatusOptions::help(launcher)
        } else {
            snapshot(launcher, args_only)
        };
        let Some(text) = text else {
            crate::exec_python(launcher, args);
        };
        if std::io::stdout().write_all(text.as_bytes()).is_ok() {
            0
        } else {
            1
        }
    }
}

fn snapshot(launcher: &OsString, args: &[OsString]) -> Option<String> {
    let words = args
        .iter()
        .map(|s| s.to_str())
        .collect::<Option<Vec<_>>>()?;
    let options = StatusOptions::from_words(&words)?;
    if options.efficiency_trends {
        return options.trend_snapshot(launcher);
    }
    let project = match options.project {
        Some("") => PathBuf::from("."),
        Some(path) => PathBuf::from(path),
        None => env::current_dir().ok()?,
    };
    if !project.is_dir() {
        return None;
    }
    let project = project.canonicalize().ok()?;
    CallbackGuard::root(launcher, "agent-os-status")?;
    let captured = StatusSnapshot::capture_time()?;
    let values = StatusState::read_cli(&project)?; // Locks released before render/fallback.
    let present = [
        project.join(".moru/run-registry.json").exists(),
        project.join(".moru/scheduler.json").exists(),
    ];
    StatusSnapshot::render(&values, &captured, present, options.validated)
}
