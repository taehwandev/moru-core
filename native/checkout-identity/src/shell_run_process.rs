//! owner: local shell-run supervisor; allowed imports: process and signal primitives,
//! the source guard and shell-run state; forbidden imports: providers, remote calls and admission policy;
//! callers/tests: agent_shell_run.py and shell-run fixtures; verification: receipts, timeouts and exit mapping.

use crate::{
    pretool_guard::CallbackGuard, python_text::PythonText, shell_run_state::ShellRunState,
};
use serde_json::json;
use std::{
    env,
    ffi::{OsStr, OsString},
    fs::File,
    io::{self, BufRead, BufReader, Write},
    os::unix::process::{CommandExt, ExitStatusExt},
    path::Path,
    process::{Child, Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

static INTERRUPTED: AtomicBool = AtomicBool::new(false);
const POLL: Duration = Duration::from_millis(50);
const HEARTBEAT: Duration = Duration::from_secs(15);

pub(crate) struct ShellRunProcess;

impl ShellRunProcess {
    pub(crate) fn run(launcher: &OsStr, args: &[OsString]) -> i32 {
        if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|v| v != "auto" && v != "rust")
            || CallbackGuard::root(launcher, "agent-shell-run").is_none()
        {
            return 125;
        }
        match dispatch(launcher, args) {
            Ok(code) => code,
            Err(error) => {
                eprintln!("Shell run: {error}");
                1
            }
        }
    }
}

fn dispatch(launcher: &OsStr, args: &[OsString]) -> io::Result<i32> {
    match args {
        [action]
            if action == "step-capability"
                || action == "start-capability"
                || action == "run-capability" =>
        {
            writeln!(io::stdout().lock(), "shell-run-v1")?;
            Ok(0)
        }
        [action, path, owner, millis]
            if action == "wait-active" || action == "wait-stop-active" =>
        {
            let owner = owner
                .to_str()
                .and_then(|v| v.parse::<i32>().ok())
                .filter(|pid| *pid > 0)
                .ok_or_else(invalid)?;
            let millis = millis
                .to_str()
                .and_then(|v| v.parse::<u64>().ok())
                .filter(|ms| *ms <= 540_000)
                .ok_or_else(invalid)?;
            let poll = if action == "wait-stop-active" {
                Duration::from_millis(100)
            } else {
                Duration::from_secs(1)
            };
            wait_active(Path::new(path), owner, Duration::from_millis(millis), poll)
        }
        [action, path, name] if action == "step" => {
            ShellRunState::open(Path::new(path))?.update(json!({"phase": label(name)?}))?;
            Ok(0)
        }
        [action, project, name, timeout, quota, command @ ..]
            if (action == "start" || action == "run") && !command.is_empty() =>
        {
            let name = label(name)?;
            let timeout = timeout
                .to_str()
                .and_then(|v| v.parse::<u32>().ok())
                .ok_or_else(invalid)?;
            let quota = quota
                .to_str()
                .and_then(|v| v.parse::<u8>().ok())
                .ok_or_else(invalid)?;
            if action == "start" {
                return detached(launcher, &args[1..]);
            }
            let state = ShellRunState::create(Path::new(project))?;
            let mut log = state.initialize(name)?;
            let (result, code) = settle_start_error(&state, || {
                let mut stdout = io::stdout().lock();
                writeln!(stdout, "{name} · {}", state.folder.display())?;
                stdout.flush()?;
                drop(stdout);
                supervise(&state, &mut log, command, timeout, quota)
            })?;
            state.update(json!({"state": result, "exitCode": code}))?;
            // Desktop attention owns notification delivery; preserve the status receipt.
            Ok(code)
        }
        _ => Err(invalid()),
    }
}

fn wait_active(path: &Path, owner: i32, timeout: Duration, poll: Duration) -> io::Result<i32> {
    let deadline = Instant::now() + timeout;
    let state = ShellRunState::open(path)?;
    let mut active_owner = state.watch_owner(owner);
    // A killed waiter must not leave a monitor polling its run until timeout.
    let caller = unsafe { libc::getppid() };
    while caller > 1 && unsafe { libc::getppid() } == caller && active_owner()? {
        // Signal zero checks for a live supervisor without sending it a signal.
        // Any uncertainty returns to the caller for an authoritative reread.
        if unsafe { libc::kill(owner, 0) } != 0 {
            break;
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            break;
        }
        thread::sleep(remaining.min(poll));
    }
    Ok(0)
}

fn settle_start_error(
    state: &ShellRunState,
    launch: impl FnOnce() -> io::Result<(&'static str, i32)>,
) -> io::Result<(&'static str, i32)> {
    launch().map_err(|error| {
        // ChildGroup has already unwound. Keep the original supervisor error.
        let _ = state.update(json!({"state": "failed", "exitCode": 1}));
        error
    })
}

fn detached(launcher: &OsStr, args: &[OsString]) -> io::Result<i32> {
    let mut cmd = Command::new(env::current_exe()?);
    cmd.arg(launcher)
        .args(["--shell-run-v1", "run"])
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut supervisor = session(&mut cmd).spawn()?;
    let pipe = supervisor.stdout.take().ok_or_else(invalid)?;
    let mut receipt = String::new();
    if BufReader::new(pipe).read_line(&mut receipt)? == 0 {
        eprintln!("Could not start shell run.");
        let code = exit_code(supervisor.wait()?);
        return Ok(if code == 0 { 1 } else { code });
    }
    write!(io::stdout().lock(), "{receipt}")?;
    Ok(0)
}

fn supervise(
    state: &ShellRunState,
    log: &mut File,
    args: &[OsString],
    timeout: u32,
    quota: u8,
) -> io::Result<(&'static str, i32)> {
    // The detached child is in its own session, so the supervisor handles a
    // foreground interrupt and reaps that group before recording the outcome.
    let old = unsafe { libc::signal(libc::SIGINT, interrupt as *const () as libc::sighandler_t) };
    if old == libc::SIG_ERR {
        return Err(io::Error::last_os_error());
    }
    let mut cmd = Command::new(&args[0]);
    cmd.args(&args[1..])
        .env("MORU_SHELL_RUN_DIR", &state.folder)
        .stdout(log.try_clone()?)
        .stderr(log.try_clone()?);
    let started = Instant::now();
    let mut child = match session(&mut cmd).spawn() {
        Ok(child) => ChildGroup(child),
        Err(error) => {
            let _ = writeln!(
                log,
                "[moru] launch failed (errno={})",
                error.raw_os_error().unwrap_or(0)
            );
            let code = if error.kind() == io::ErrorKind::NotFound {
                127
            } else {
                126
            };
            return Ok(("failed", code));
        }
    };
    state.update(json!({"state": "running"}))?;
    let mut heartbeat = Instant::now();
    loop {
        if let Some(status) = child.0.try_wait()? {
            let code = exit_code(status);
            return Ok(if code == 0 {
                ("done", 0)
            } else if status.code() == Some(i32::from(quota)) {
                ("quota_limited", code)
            } else {
                ("failed", code)
            });
        }
        if INTERRUPTED.load(Ordering::Relaxed) {
            return Ok(("failed", 130));
        }
        if timeout > 0 && started.elapsed() >= Duration::from_secs(timeout.into()) {
            return Ok(("timed_out", 124));
        }
        if heartbeat.elapsed() >= HEARTBEAT {
            state.update(json!({}))?;
            heartbeat = Instant::now();
        }
        thread::sleep(POLL);
    }
}

struct ChildGroup(Child);

impl Drop for ChildGroup {
    fn drop(&mut self) {
        if !matches!(self.0.try_wait(), Ok(Some(_))) {
            unsafe { libc::kill(-(self.0.id() as i32), libc::SIGKILL) };
            let _ = self.0.wait();
        }
    }
}

fn session(cmd: &mut Command) -> &mut Command {
    // setsid is async-signal-safe in the post-fork child.
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() < 0 {
                Err(io::Error::last_os_error())
            } else {
                Ok(())
            }
        })
    }
}

extern "C" fn interrupt(_: libc::c_int) {
    INTERRUPTED.store(true, Ordering::Relaxed);
}

fn exit_code(status: std::process::ExitStatus) -> i32 {
    status
        .code()
        .unwrap_or_else(|| 128 + status.signal().unwrap_or(1))
}

fn label(value: &OsStr) -> io::Result<&str> {
    let text = value.to_str().ok_or_else(invalid)?;
    let mut chars = text.chars();
    if text.chars().count() > 48
        || !chars
            .next()
            .is_some_and(|c| c == '-' || PythonText::word(c))
        || chars.any(|c| !matches!(c, ' ' | '.' | '-') && !PythonText::word(c))
    {
        return Err(invalid());
    }
    Ok(text)
}

fn invalid() -> io::Error {
    io::Error::from(io::ErrorKind::InvalidInput)
}

#[test]
fn wait_observes_only_an_owned_live_run_without_writing() {
    let project = env::temp_dir().join(format!("moru-wait-{}", std::process::id()));
    std::fs::create_dir(&project).unwrap();
    let state = ShellRunState::create(&project).unwrap();
    drop(state.initialize("test").unwrap());
    let status = state.folder.join("status.json");
    let bytes = std::fs::read(&status).unwrap();
    let owner = std::process::id() as i32;
    let mut active_owner = state.watch_owner(owner);
    assert!(active_owner().unwrap());
    assert!(active_owner().unwrap());
    assert!(!state.watch_owner(owner + 1)().unwrap());
    for action in ["wait-active", "wait-stop-active"] {
        let mut args = [
            OsString::from(action),
            state.folder.as_os_str().to_owned(),
            owner.to_string().into(),
            "0".into(),
        ];
        assert_eq!(dispatch(OsStr::new("unused"), &args).unwrap(), 0);
        args[3] = "540001".into();
        assert!(dispatch(OsStr::new("unused"), &args).is_err());
        args[3] = "0".into();
        args[2] = "0".into();
        assert!(dispatch(OsStr::new("unused"), &args).is_err());
    }
    assert_eq!(std::fs::read(&status).unwrap(), bytes);
    assert!(!state.folder.join("control.json").exists());
    assert!(!state.folder.join(".status.json.lock").exists());
    state
        .update(json!({"state":"failed","exitCode":7}))
        .unwrap();
    assert!(!active_owner().unwrap());
    std::fs::remove_file(&status).unwrap();
    std::os::unix::fs::symlink(state.folder.join("output.log"), &status).unwrap();
    assert!(active_owner().is_err());
    std::fs::remove_dir_all(project).unwrap();
}

#[test]
fn broken_receipt_preserves_error_and_settles_state() {
    let project = env::temp_dir().join(format!("moru-receipt-{}", std::process::id()));
    std::fs::create_dir(&project).unwrap();
    let state = ShellRunState::create(&project).unwrap();
    drop(state.initialize("test").unwrap());
    let error = settle_start_error(&state, || Err(io::ErrorKind::BrokenPipe.into())).unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::BrokenPipe);
    let status: serde_json::Value =
        serde_json::from_reader(File::open(state.folder.join("status.json")).unwrap()).unwrap();
    assert_eq!(status["state"], "failed");
    assert_eq!(status["exitCode"], 1);
    std::fs::remove_dir_all(project).unwrap();
}
