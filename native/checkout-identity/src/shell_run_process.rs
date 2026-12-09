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
            let mut stdout = io::stdout().lock();
            writeln!(stdout, "{name} · {}", state.folder.display())?;
            stdout.flush()?;
            drop(stdout);
            let (result, code) = supervise(&state, &mut log, command, timeout, quota)?;
            state.update(json!({"state": result, "exitCode": code}))?;
            notify(name, result, &mut log);
            Ok(code)
        }
        _ => Err(invalid()),
    }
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

#[cfg(not(target_os = "macos"))]
fn notify(_: &str, _: &str, _: &mut File) {}

#[cfg(target_os = "macos")]
fn notify(name: &str, state: &str, log: &mut File) {
    let title = match state {
        "done" => "완료",
        "quota_limited" => "사용 한도 중단",
        "timed_out" => "시간 초과",
        _ => "실패",
    };
    let script = "on run argv\n display notification (item 1 of argv) with title \"Moru\"\nend run";
    let outcome = Command::new("/usr/bin/osascript")
        .args(["-e", script, &format!("{name} · {title}")])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .and_then(|mut child| {
            let began = Instant::now();
            while began.elapsed() < Duration::from_secs(5) {
                if let Some(status) = child.try_wait()? {
                    return Ok(format!("exit={}", exit_code(status)));
                }
                thread::sleep(POLL);
            }
            let _ = child.kill();
            let _ = child.wait();
            Ok("TimeoutExpired".into())
        });
    let _ = writeln!(
        log,
        "\n[moru] osascript display notification {}",
        outcome.as_deref().unwrap_or("OSError")
    );
}
