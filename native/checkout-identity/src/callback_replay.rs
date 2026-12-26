//! Preserve one raw callback input when a native proof cannot decide.
use std::{
    ffi::OsString,
    io::{self, Read},
    os::unix::process::ExitStatusExt,
    process::{Command, Stdio},
};

pub(crate) struct CallbackReplay;

impl CallbackReplay {
    pub(crate) fn python(launcher: &OsString, args: &[OsString], raw: &[u8]) -> i32 {
        Self::python_reader(launcher, args, raw)
    }

    // A declined Bash request already passed through native dispatch. Select
    // the reference backend for this child so its imports cannot retry probes.
    pub(crate) fn bash(launcher: &OsString, args: &[OsString], raw: &[u8]) -> i32 {
        let mut command = Command::new("python3");
        command.env("MORU_LAUNCHER_BACKEND", "python");
        Self::stream(command.arg(launcher).args(args), raw)
    }

    pub(crate) fn python_reader(launcher: &OsString, args: &[OsString], input: impl Read) -> i32 {
        Self::stream(Command::new("python3").arg(launcher).args(args), input)
    }

    fn stream(command: &mut Command, mut input: impl Read) -> i32 {
        let child = command.stdin(Stdio::piped()).spawn();
        let mut child = match child {
            Ok(child) => child,
            Err(error) => {
                eprintln!("moru-native-launcher: Python compatibility path unavailable: {error}");
                return 127;
            }
        };
        if let Some(mut pipe) = child.stdin.take() {
            let _ = io::copy(&mut input, &mut pipe);
        }
        match child.wait() {
            Ok(status) => status
                .code()
                .unwrap_or_else(|| 128 + status.signal().unwrap_or(1)),
            Err(_) => 1,
        }
    }
}
