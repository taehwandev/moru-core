//! owner: OverheadCommand; allowed imports: source guard, CLI/report/formatter and explicit output;
//! forbidden imports: providers, state mutation; callers/tests: launcher, native overhead CLI;
//! verification: portable output, ordered file writes and no replay after an output attempt.
use crate::{
    overhead_cli::OverheadCli, overhead_clock::OverheadClock, overhead_report::OverheadReport,
    overhead_report_text::OverheadReportText, pretool_guard::CallbackGuard,
    python_text::PythonText,
};
use std::{
    ffi::OsString,
    fs,
    io::{self, ErrorKind, Write},
    path::{Path, PathBuf},
};
pub(crate) struct OverheadCommand;
impl OverheadCommand {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        let Some(code) = Self::report(launcher, &args[1..], false) else {
            crate::exec_python(launcher, args);
        };
        code
    }
    pub(crate) fn stdout_probe(launcher: &OsString, args: &[OsString]) -> i32 {
        Self::report(launcher, args, true).unwrap_or(125)
    }
    fn report(launcher: &OsString, args: &[OsString], stdout_only: bool) -> Option<i32> {
        let root = CallbackGuard::root(launcher, "overhead-report")?;
        let home = std::env::var_os("HOME").map(PathBuf::from)?;
        if home.to_str().is_none_or(|s| s.starts_with("//")) {
            return None;
        }
        let home = home.components().collect::<PathBuf>();
        let root = Self::default_root(&root);
        let parsed = OverheadCli::parse(&root, &home, args)?;
        if let Some(code) = parsed.exit {
            return Some(code);
        }
        if stdout_only
            && [&parsed.out, &parsed.md]
                .iter()
                .any(|path| path.as_deref().is_some_and(|s| !s.is_empty()))
        {
            return None;
        }
        let clock = OverheadClock::for_report(
            parsed.since.as_deref(),
            parsed.until.as_deref(),
            parsed.days,
        )?;
        let Some(clock) = clock else {
            eprintln!("--since/--until must be ISO timestamps");
            return Some(1);
        };
        let report = OverheadReport::build(&parsed, &clock)?;
        Self::output(&parsed, &report)
    }
    fn output(parsed: &OverheadCli, report: &crate::python_json::Value) -> Option<i32> {
        let mut output = OverheadReportText::json_value(report)?;
        output.push('\n');
        let markdown = parsed.md.as_deref().filter(|path| !path.is_empty());
        let markdown = if let Some(path) = markdown {
            let text = OverheadReportText::markdown_value(report)?;
            Some((path, text))
        } else {
            None
        };
        // The old writer truncates and writes JSON first. A later Markdown
        // failure keeps that output and must never cause the command to replay.
        let written = match parsed.out.as_deref().filter(|path| !path.is_empty()) {
            Some(path) => Self::write_file(path, &output),
            None => io::stdout().write_all(output.as_bytes()).is_ok(),
        };
        if !written {
            return Some(1);
        }
        Some(match markdown {
            Some((path, text)) if !Self::write_file(path, &text) => 1,
            _ => 0,
        })
    }
    fn write_file(path: &str, text: &str) -> bool {
        // Match pathlib on Unix, including literal tildes, preserved "..", a
        // leading double slash and removal of trailing slashes and ".".
        let prefix = if path.starts_with("//") && !path.starts_with("///") {
            "//"
        } else if path.starts_with('/') {
            "/"
        } else {
            ""
        };
        let parts: Vec<_> = path
            .split('/')
            .filter(|part| !part.is_empty() && *part != ".")
            .collect();
        let path = if prefix.is_empty() && parts.is_empty() {
            ".".to_owned()
        } else {
            format!("{prefix}{}", parts.join("/"))
        };
        match fs::write(&path, text) {
            Ok(()) => true,
            Err(error) => {
                let name = match error.kind() {
                    ErrorKind::NotFound => "FileNotFoundError",
                    ErrorKind::PermissionDenied => "PermissionError",
                    ErrorKind::IsADirectory => "IsADirectoryError",
                    ErrorKind::NotADirectory => "NotADirectoryError",
                    _ => "OSError",
                };
                eprintln!("{name}: {error}: {}", PythonText::repr(&path));
                false
            }
        }
    }
    fn default_root(root: &Path) -> PathBuf {
        let Some(parent) = root.parent() else {
            return root.to_owned();
        };
        if let Some(name) = parent
            .file_name()
            .and_then(|s| s.to_str())
            .and_then(|s| s.strip_suffix("-worktrees"))
        {
            parent.with_file_name(name)
        } else {
            root.to_owned()
        }
    }
}
