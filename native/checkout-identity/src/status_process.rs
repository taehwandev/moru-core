//! Native basic status ingress; unsupported/uncertain paths exec the Python owner.
//! Owner: prepared status dispatch. Allowed: source guard, status state/snapshot, std.
//! Forbidden: state initialization, lifecycle policy and external work.
//! Callers/tests: native launcher; generated native status and consumer tests.
//! Verification: canonical output and lock/contention/source/CLI fallback parity.
use crate::{
    long_run_status::LongRunStatus, pretool_guard::CallbackGuard, status_snapshot::StatusSnapshot,
    status_state::StatusState, status_trend_cli::StatusOptions,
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
        let probe = args.get(1).is_some_and(|arg| arg == "--native-probe");
        let args_only = if probe { &args[2..] } else { &args[1..] };
        let text = if matches!(args_only, [flag] if flag == "--help" || flag == "-h") {
            StatusOptions::help(launcher)
        } else {
            snapshot(launcher, args_only, probe)
        };
        let Some(text) = text else {
            if probe {
                return 125;
            }
            env::set_var("MORU_STATUS_NATIVE_DECLINED", "1");
            crate::exec_python(launcher, args);
        };
        if std::io::stdout().write_all(text.as_bytes()).is_ok() {
            0
        } else {
            1
        }
    }
}

fn snapshot(launcher: &OsString, args: &[OsString], prepared_only: bool) -> Option<String> {
    let words = args
        .iter()
        .map(|s| s.to_str())
        .collect::<Option<Vec<_>>>()?;
    let options = StatusOptions::from_words(&words)?;
    if options.goal_usage.is_some() {
        return options.goal_report(launcher);
    }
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
    if options.long_runs {
        return LongRunStatus::render(&project);
    }
    let captured = StatusSnapshot::capture_time()?;
    // The direct probe only reads prepared state. The normal alias retains
    // its existing ability to initialize local locks.
    let values = if prepared_only {
        StatusState::read(&project)?
    } else {
        StatusState::read_cli(&project)?
    };
    let present = [
        project.join(".moru/run-registry.json").exists(),
        project.join(".moru/scheduler.json").exists(),
    ];
    StatusSnapshot::render(&values, &captured, present, options.validated)
}
