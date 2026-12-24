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
        let public = &args[1..];
        // Supply a layout, never a verdict. The public parser must still see
        // earlier options, missing operands and the end-of-options marker.
        let mut native = Vec::with_capacity(public.len() + 3);
        if let Some(layout) = Self::help_layout(public) {
            native.push(layout);
        } else {
            // Use the lowest supported caller limit without an interpreter.
            native.push("--stable-errors-only".into());
            native.push("--int-max-str-digits=640".into());
        }
        native.push("--public-args".into());
        native.extend_from_slice(public);
        match BehaviorEvalCli::run(&native) {
            78 => crate::exec_python(launcher, args),
            code => code,
        }
    }

    fn help_layout(args: &[OsString]) -> Option<OsString> {
        if !args.iter().any(|flag| matches!(
            flag.to_str(),
            Some("-h" | "--h" | "--he" | "--hel" | "--help")
        ))
            // Some argparse versions pre-scan ambiguous prefixes even after help.
            || args.iter().any(|word| word.as_encoded_bytes().starts_with(b"--="))
            || std::io::stdout().is_terminal()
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
        Some(format!("--help-layout={layout},{}", columns - 2).into())
    }
}
