//! owner: plain standalone help for the run retention CLI.
//! allowed imports: argparse layout, environment and terminal profile.
//! forbidden imports: filesystem, Git, Python and application effects.
//! callers/tests: read-only CLI ingress and synthetic no-Python CLI fixtures.
//! verification: stable help output for ordinary noninteractive terminals.
use crate::argparse_help::ArgparseHelp;
use std::{
    env,
    ffi::OsString,
    io::{self, IsTerminal, Write},
};

pub(crate) struct LocalCliHelp;

impl LocalCliHelp {
    fn width(args: &[OsString]) -> Option<usize> {
        let [arg] = args else { return None };
        let arg = arg.to_str()?;
        let prefix = arg.starts_with("--") && arg.len() > 2 && "--help".starts_with(arg);
        if !(arg == "-h" || arg == "--help" || prefix)
            || io::stdout().is_terminal()
            || io::stderr().is_terminal()
            || ["FORCE_COLOR", "PYTHON_COLORS", "LANGUAGE"]
                .iter()
                .any(|key| env::var_os(key).is_some())
        {
            return None;
        }
        for key in ["LC_ALL", "LC_MESSAGES", "LANG"] {
            if let Some(locale) = env::var_os(key) {
                if !matches!(
                    locale.to_str()?,
                    "" | "C" | "POSIX" | "C.UTF-8" | "en_US.UTF-8"
                ) {
                    return None;
                }
            }
        }
        let columns = match env::var_os("COLUMNS") {
            Some(value) => value.to_str()?.trim().parse::<usize>().ok()?,
            None => 80,
        };
        (72..=512).contains(&columns).then(|| columns - 2)
    }

    pub(crate) fn retention(args: &[OsString]) -> Option<i32> {
        let width = Self::width(args)?;
        let rows = [
            ("-h, --help", "show this help message and exit"),
            ("--project PROJECT", ""),
            ("--keep KEEP", ""),
            ("--abandoned-after-seconds ABANDONED_AFTER_SECONDS", "an unfinished run untouched for this long has been abandoned rather than paused, and becomes removable"),
            ("--orphan-after-seconds ORPHAN_AFTER_SECONDS", "a run the registry no longer records, untouched for this long, becomes removable"),
            ("--apply", "remove the runs listed as removable; without it, only report"),
        ];
        let text = ArgparseHelp::help(
            "runs-prune.py",
            &[
                "[-h]",
                "[--project PROJECT]",
                "[--keep KEEP]",
                "[--abandoned-after-seconds ABANDONED_AFTER_SECONDS]",
                "[--orphan-after-seconds ORPHAN_AFTER_SECONDS]",
                "[--apply]",
            ],
            "Report and remove finished run evidence that nothing can still resume.",
            env!("MORU_ARGPARSE_OPTIONS_TITLE"),
            &rows,
            width,
        );
        Some(Self::write(&text))
    }

    fn write(text: &str) -> i32 {
        let mut out = io::stdout().lock();
        i32::from(
            out.write_all(text.as_bytes())
                .and_then(|()| out.flush())
                .is_err(),
        )
    }
}
