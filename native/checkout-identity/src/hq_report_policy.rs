//! owner: HqReportPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child hq_report_envelope_policy;
//! forbidden imports: filesystem, process, environment, clocks, lifecycle writers;
//! callers/tests: scripts/agent_hq_report.py, hq_report_policy_tests.rs, test_agent_hq_report_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_hq_report tests.test_agent_hq_report_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "hq_report_envelope_policy.rs"]
mod envelope;

const DECISION_FLAGS: &str = "--help --project --question --evidence --result --option";

pub(super) struct HqReportPolicy;

impl HqReportPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "hq-report-cli-validate" => validate_cli(payload),
            "hq-report-normalize-fields" => {
                envelope::HqReportEnvelopePolicy::normalize_fields(payload)
            }
            "hq-report-overwrite-guard" => {
                envelope::HqReportEnvelopePolicy::overwrite_guard(payload)
            }
            "hq-report-validate-envelope" => {
                envelope::HqReportEnvelopePolicy::validate_envelope(payload)
            }
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn one_line(text: &str) -> String {
    text.split(PythonText::whitespace)
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

fn is_safe_run_id(run_id: &str) -> bool {
    let b = run_id.as_bytes();
    (1..=128).contains(&b.len())
        && !run_id.contains("..")
        && (b[0].is_ascii_alphanumeric() || b[0] == b'_')
        && b[1..]
            .iter()
            .all(|&c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'-'))
}

fn match_decision_flag(name: &str) -> Option<&'static str> {
    (name.len() >= 3 && name.starts_with("--"))
        .then(|| DECISION_FLAGS.split(' ').find(|f| f.starts_with(name)))?
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "action": Value::Null, "project": Value::Null,
        "question": Value::Null, "evidence": Value::Null, "result": Value::Null,
        "options": Vec::<&str>::new(), "exit_code": code,
        "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    if argv.is_empty() {
        return Some(cli_err("missing_action", "action"));
    }
    if argv[0] == "-h" || (argv[0].len() >= 3 && "--help".starts_with(argv[0])) {
        return Some(cli_reply("help", 0, None, None));
    }
    if argv[0] != "decision" {
        return Some(cli_err("invalid_action", argv[0]));
    }
    let (mut project, mut question, mut evidence, mut result) = (None, None, "", "");
    let (mut options, mut extras, mut after_dd, mut idx) = (Vec::new(), Vec::new(), false, 1usize);
    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if after_dd || token == "--" {
            after_dd = true;
            extras.push(token);
            continue;
        }
        if token == "-h" {
            return Some(cli_reply("help", 0, None, None));
        }
        if token.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_decision_flag(name) {
            Some("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", 0, None, None)
                });
            }
            Some(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                match flag {
                    "--project" => project = Some(value),
                    "--question" => question = Some(value),
                    "--evidence" => evidence = value,
                    "--result" => result = value,
                    "--option" => options.push(value),
                    _ => {}
                }
            }
            None => extras.push(token),
        }
    }
    match (project, question) {
        (None, None) => Some(cli_err("missing_required", "--project, --question")),
        (None, Some(_)) => Some(cli_err("missing_required", "--project")),
        (Some(_), None) => Some(cli_err("missing_required", "--question")),
        (Some(_), Some(_)) if !extras.is_empty() => {
            Some(cli_err("unrecognized_arguments", &extras.join(" ")))
        }
        (Some(p), Some(q)) => Some(json!({
            "status": "ok", "action": "decision", "project": p, "question": q,
            "evidence": evidence, "result": result, "options": options,
            "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
        })),
    }
}

#[cfg(test)]
#[path = "hq_report_policy_tests.rs"]
mod tests;
