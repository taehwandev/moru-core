//! owner: BehaviorTraceCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: behavior_trace_policy.rs, scripts/agent_behavior_trace.py, behavior_trace_policy_tests.rs, test_agent_behavior_trace_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_behavior_trace tests.test_agent_behavior_trace_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const FLAGS: &[&str] = &[
    "--help",
    "--review-record",
    "--provider",
    "--case-id",
    "--native-executable",
];
const PROVIDERS: &[&str] = &["codex", "claude", "agy"];

pub(super) struct BehaviorTraceCliPolicy;

impl BehaviorTraceCliPolicy {
    pub(super) fn parse(payload: &Value) -> Option<Value> {
        let argv = payload
            .as_object()?
            .get("argv")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<&str>>>()?;
        let (mut record, mut provider, mut case_id, mut executable) = (None, None, None, None);
        let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
        while idx < argv.len() {
            let tok = argv[idx];
            idx += 1;
            if after_dd {
                extras.push(tok);
                continue;
            }
            if tok == "--" {
                after_dd = true;
                continue;
            }
            if tok == "-h" {
                return Some(reply("help", None, None, None, None, 0, None, None));
            }
            if tok.starts_with("-h") {
                return None;
            }
            let (name, inline) = tok
                .split_once('=')
                .map_or((tok, None), |(k, v)| (k, Some(v)));
            let Some(option) = match_flag(name) else {
                extras.push(tok);
                continue;
            };
            if option == "--help" {
                return Some(if inline.is_some() {
                    err("ignored_argument", "-h/--help")
                } else {
                    reply("help", None, None, None, None, 0, None, None)
                });
            }
            let value = match inline {
                Some(v) => v,
                None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                    let v = argv[idx];
                    idx += 1;
                    v
                }
                None => return Some(err("expected_argument", option)),
            };
            match option {
                "--review-record" => record = Some(if value.is_empty() { "." } else { value }),
                "--provider" => {
                    if !PROVIDERS.contains(&value) {
                        return Some(err("invalid_choice", "--provider"));
                    }
                    provider = Some(value);
                }
                "--case-id" => case_id = Some(value),
                "--native-executable" => {
                    executable = Some(if value.is_empty() { "." } else { value })
                }
                _ => return None,
            }
        }
        let mut missing = Vec::new();
        for (flag, present) in [
            ("--review-record", record.is_some()),
            ("--provider", provider.is_some()),
            ("--case-id", case_id.is_some()),
            ("--native-executable", executable.is_some()),
        ] {
            if !present {
                missing.push(flag);
            }
        }
        if !missing.is_empty() {
            return Some(err("missing_required", &missing.join(", ")));
        }
        if !extras.is_empty() {
            return Some(err("unrecognized_arguments", &extras.join(" ")));
        }
        Some(reply(
            "ok", record, provider, case_id, executable, 0, None, None,
        ))
    }
}

fn match_flag(name: &str) -> Option<&'static str> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    FLAGS.iter().copied().find(|flag| flag.starts_with(name))
}

#[allow(clippy::too_many_arguments)]
fn reply(
    status: &str,
    record: Option<&str>,
    provider: Option<&str>,
    case_id: Option<&str>,
    executable: Option<&str>,
    exit_code: i64,
    kind: Option<&str>,
    detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "review_record": record, "provider": provider, "case_id": case_id,
        "native_executable": executable, "exit_code": exit_code, "error_kind": kind,
        "error_detail": detail,
    })
}

fn err(kind: &str, detail: &str) -> Value {
    reply("error", None, None, None, None, 2, Some(kind), Some(detail))
}
