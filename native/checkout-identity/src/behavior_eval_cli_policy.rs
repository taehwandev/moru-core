//! owner: BehaviorEvalCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, providers, subprocesses, environment, or clocks;
//! callers/tests: behavior_eval_policy.rs, scripts/agent_behavior_eval.py, behavior_eval_policy_tests.rs, test_agent_behavior_eval_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_behavior_eval tests.test_agent_behavior_eval_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const FLAGS: &[&str] = &[
    "--help",
    "--cases",
    "--traces",
    "--artifact-root",
    "--providers",
];
const PROVIDERS: &[&str] = &["codex", "claude", "agy"];

pub(super) struct BehaviorEvalCliPolicy;

impl BehaviorEvalCliPolicy {
    pub(super) fn parse(payload: &Value) -> Option<Value> {
        let argv = payload
            .as_object()?
            .get("argv")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<&str>>>()?;
        let (mut cases, mut traces, mut artifact_root) = (None, None, None);
        let mut raw_providers: Option<Vec<&str>> = None;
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
            if option == "--providers" {
                let mut collected = Vec::new();
                if let Some(v) = inline {
                    collected.push(v);
                } else {
                    while idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) {
                        collected.push(argv[idx]);
                        idx += 1;
                    }
                }
                if collected.is_empty() {
                    return Some(err("expected_argument", "--providers"));
                }
                raw_providers = Some(collected);
                continue;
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
                "--cases" => cases = Some(value),
                "--traces" => traces = Some(value),
                "--artifact-root" => artifact_root = Some(value),
                _ => return None,
            }
        }
        let mut missing = Vec::new();
        for (name, present) in [
            ("--cases", cases.is_some()),
            ("--traces", traces.is_some()),
            ("--artifact-root", artifact_root.is_some()),
        ] {
            if !present {
                missing.push(name);
            }
        }
        if !missing.is_empty() {
            return Some(err("missing_required", &missing.join(", ")));
        }
        if !extras.is_empty() {
            return Some(err("unrecognized_arguments", &extras.join(" ")));
        }
        let providers = match raw_providers {
            None => None,
            Some(items) => {
                let mut out = Vec::new();
                for raw in items {
                    for part in raw.split(',') {
                        let trimmed = part.trim_matches(PythonText::whitespace);
                        if trimmed.is_empty() {
                            return Some(err(
                                "empty_provider_token",
                                "empty provider token in --providers",
                            ));
                        }
                        if !PROVIDERS.contains(&trimmed) || out.contains(&trimmed) {
                            return Some(err("invalid_provider", trimmed));
                        }
                        out.push(trimmed);
                    }
                }
                Some(out)
            }
        };
        Some(reply(
            "ok",
            cases,
            traces,
            artifact_root,
            providers.as_deref(),
            0,
            None,
            None,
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
    cases: Option<&str>,
    traces: Option<&str>,
    artifact_root: Option<&str>,
    providers: Option<&[&str]>,
    exit_code: i64,
    kind: Option<&str>,
    detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "cases": cases, "traces": traces, "artifact_root": artifact_root,
        "providers": providers, "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
    })
}

fn err(kind: &str, detail: &str) -> Value {
    reply("error", None, None, None, None, 2, Some(kind), Some(detail))
}
