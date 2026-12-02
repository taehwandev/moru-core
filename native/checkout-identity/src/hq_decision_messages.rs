//! Owner: no-effect HQ CLI help and required-argument diagnostics.
//! Allowed imports: standard terminal/env inspection, argparse layout and response JSON.
//! Forbidden imports: report assembly, files, provider calls and Python.
//! Callers/tests: HQ decision CLI and generated launcher HQ tests.
//! Verification: standard-width stdout/stderr, exit-code parity and no report side effects.
use super::reply;
use crate::argparse_help::ArgparseHelp;
use serde_json::Value;
use std::{
    env,
    io::{self, IsTerminal},
};

const PROGRAM: &str = "agent_hq_report.py";
const OPTIONS: &str = env!("MORU_ARGPARSE_OPTIONS_TITLE");
const DECISION_PARTS: &[&str] = &[
    "[-h]",
    "--project PROJECT",
    "--question QUESTION",
    "[--evidence EVIDENCE]",
    "[--result RESULT]",
    "[--option OPTION]",
];

fn standard_width() -> bool {
    // Preserve uncommon widths and color-enabled modern argparse output.
    match env::var("COLUMNS") {
        Ok(value) if value == "80" => {}
        Err(env::VarError::NotPresent) if !io::stdout().is_terminal() => {}
        _ => return false,
    }
    env!("MORU_ARGPARSE_SHORT_HELP") != "eager"
        || (env::var_os("FORCE_COLOR").is_none()
            && env::var_os("PYTHON_COLORS").is_none()
            && !io::stdout().is_terminal()
            && !io::stderr().is_terminal())
}

fn usage(decision: bool) -> String {
    if decision {
        ArgparseHelp::usage("agent_hq_report.py decision", DECISION_PARTS, 78)
    } else {
        ArgparseHelp::usage(PROGRAM, &["[-h]", "{decision} ..."], 78)
    }
}

pub(super) struct DecisionMessages;

impl DecisionMessages {
    pub(super) fn standalone(args: &[Value]) -> Option<Value> {
        let help = |arg: &Value| matches!(arg.as_str(), Some("-h" | "--help"));
        let (decision, body) = match args {
        [] if standard_width() => {
            let error = format!("{}{PROGRAM}: error: the following arguments are required: action\n", usage(false));
            return Some(reply(2, "", &error));
        }
        [arg] if help(arg) => (false, format!(
            "\nReport an HQ decision the worker cannot make.\n\npositional arguments:\n  {{decision}}\n    decision  stop on a contradiction and ask the operator once\n\n{OPTIONS}\n  -h, --help  show this help message and exit\n"
        )),
        [action, arg] if action.as_str() == Some("decision") && help(arg) => (true, format!(
            "\n{OPTIONS}\n  -h, --help           show this help message and exit\n  --project PROJECT\n  --question QUESTION\n  --evidence EVIDENCE\n  --result RESULT\n  --option OPTION\n"
        )),
        _ => return None,
    };
        standard_width().then(|| reply(0, &(usage(decision) + &body), ""))
    }

    pub(super) fn missing(project: bool, question: bool) -> Option<Value> {
        let missing = match (project, question) {
            (true, true) => "--project, --question",
            (true, false) => "--project",
            (false, true) => "--question",
            (false, false) => return None,
        };
        standard_width().then(|| {
            let error = format!(
                "{}{PROGRAM} decision: error: the following arguments are required: {missing}\n",
                usage(true)
            );
            reply(2, "", &error)
        })
    }
}
