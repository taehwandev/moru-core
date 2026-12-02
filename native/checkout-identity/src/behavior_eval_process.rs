//! owner: user-facing behavior-eval launcher route; allowed imports: native
//! grader, source and encoding checks, exact Python fallback. Forbidden:
//! provider calls and evaluation policy. Callers/tests: launcher and CLI parity.

use crate::{
    behavior_eval_cli::BehaviorEvalCli, pretool_guard::CallbackGuard,
    python_encoding::PythonEncoding,
};
use std::{env, ffi::OsString, io::IsTerminal};

pub(crate) struct BehaviorEvalProcess;

impl BehaviorEvalProcess {
    pub(crate) fn run(launcher: &OsString, args: &[OsString]) -> i32 {
        if CallbackGuard::root(launcher, "behavior-eval").is_none() || !PythonEncoding::utf8() {
            crate::exec_python(launcher, args);
        }
        if let [flag] = &args[1..] {
            if let Some(code) = Self::help(flag) {
                return code;
            }
        }
        // Use the lowest supported caller limit without starting an interpreter.
        // A larger integer, syntax profile, or customized environment is replayed
        // through the original parser instead of assuming the builder's choices.
        let native: Vec<_> = [
            "--stable-errors-only",
            "--int-max-str-digits=640",
            "--public-args",
        ]
        .into_iter()
        .map(OsString::from)
        .chain(args[1..].iter().cloned())
        .collect();
        match BehaviorEvalCli::run(&native) {
            78 => crate::exec_python(launcher, args),
            code => code,
        }
    }

    fn help(flag: &OsString) -> Option<i32> {
        if !matches!(
            flag.to_str(),
            Some("-h" | "--h" | "--he" | "--hel" | "--help")
        ) || std::io::stdout().is_terminal()
            || ["FORCE_COLOR", "PYTHON_COLORS", "LANGUAGE", "LC_MESSAGES"]
                .iter()
                .any(|name| env::var_os(name).is_some())
        {
            return None;
        }
        let locale = ["LC_ALL", "LANG"]
            .into_iter()
            .filter_map(env::var_os)
            .find(|value| !value.is_empty());
        if locale.is_some_and(|value| {
            !matches!(
                value.to_str(),
                Some("C" | "POSIX" | "C.UTF-8" | "en_US.UTF-8")
            )
        }) {
            return None;
        }
        let layout = env!("MORU_BEHAVIOR_HELP_LAYOUT");
        if layout.is_empty() {
            return None;
        }
        let columns = match env::var("COLUMNS") {
            Ok(value) => value.trim().parse::<i64>().ok()?.max(0),
            Err(env::VarError::NotPresent) => 80,
            Err(_) => return None,
        };
        if !(34..=514).contains(&columns) {
            return None;
        }
        let code = BehaviorEvalCli::run(&[
            format!("--help-layout={layout},{}", columns - 2).into(),
            "--public-args".into(),
            flag.clone(),
        ]);
        (code != 78).then_some(code)
    }
}
