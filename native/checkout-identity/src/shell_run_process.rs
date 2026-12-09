//! owner: native shell-run phase command; allowed imports: guarded local state and Unicode;
//! forbidden imports: providers and remote calls; callers/tests: agent_shell_run.py and shell-run fixtures;
//! verification: guarded capability, label and run-directory validation.

use crate::{
    pretool_guard::CallbackGuard, python_text::PythonText, shell_run_state::ShellRunState,
};
use serde_json::json;
use std::{
    env,
    ffi::{OsStr, OsString},
    io::{self, Write},
    path::Path,
};
pub(crate) struct ShellRunProcess;

impl ShellRunProcess {
    pub(crate) fn run(launcher: &OsStr, args: &[OsString]) -> i32 {
        if env::var_os("MORU_LAUNCHER_BACKEND").is_some_and(|v| v != "auto" && v != "rust")
            || CallbackGuard::root(launcher, "agent-shell-run").is_none()
        {
            return 125;
        }
        match dispatch(args) {
            Ok(code) => code,
            Err(error) => {
                eprintln!("Shell run: {error}");
                1
            }
        }
    }
}

fn dispatch(args: &[OsString]) -> io::Result<i32> {
    match args {
        [action] if action == "step-capability" => {
            writeln!(io::stdout().lock(), "shell-run-v1")?;
            Ok(0)
        }
        [action, path, name] if action == "step" => {
            ShellRunState::open(Path::new(path))?.update(json!({"phase": label(name)?}))?;
            Ok(0)
        }
        _ => Err(invalid()),
    }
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
