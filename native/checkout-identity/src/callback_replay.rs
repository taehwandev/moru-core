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

    pub(crate) fn python_reader(
        launcher: &OsString,
        args: &[OsString],
        mut input: impl Read,
    ) -> i32 {
        let mut python = Command::new("python3");
        // A declined pretool call belongs entirely to the Python backend.
        // Otherwise even a single denial can start a dozen registry and
        // completion probes, each validating the same sources again.
        if matches!(
            args.first().and_then(|a| a.to_str()),
            Some("claude-pretool-gate" | "codex-pretool-gate")
        ) {
            python.env("MORU_LAUNCHER_BACKEND", "python");
        }
        let child = python
            .arg(launcher)
            .args(args)
            .stdin(Stdio::piped())
            .spawn();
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
