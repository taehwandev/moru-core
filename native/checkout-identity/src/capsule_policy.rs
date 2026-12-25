//! owner: CapsulePolicy; allowed imports: serde_json, crate::python_text::PythonText, and child capsule_receipt_policy;
//! forbidden imports: filesystem, process, environment, clocks, capsule or ledger writers;
//! callers/tests: scripts/agent_execution_capsule.py, scripts/agent_execution_capsule_docs.py, scripts/agent_execution_capsule_bindings.py, capsule_policy_tests.rs, test_agent_execution_capsule_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_execution_capsule tests.test_agent_execution_capsule_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "capsule_receipt_policy.rs"]
mod receipts;

const REFRESH_FLAGS: &[&str] = &["--help", "--project", "--rules", "--evidence", "--output"];
const CHECK_FLAGS: &[&str] = &["--help", "--project", "--rules", "--evidence", "--capsule"];

pub(super) struct CapsulePolicy;

impl CapsulePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "capsule-policy-cli-parse" => parse_cli(payload),
            "capsule-doc-receipt-policy" => receipts::CapsuleReceiptPolicy::evaluate(payload),
            "capsule-binding-checks" => receipts::CapsuleReceiptPolicy::binding_checks(payload),
            "capsule-refresh-policy" => refresh_policy(payload),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn is_sha256(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn match_sub_flag(name: &str, flags: &[&'static str]) -> Option<&'static str> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    flags.iter().copied().find(|flag| flag.starts_with(name))
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "action": Value::Null, "project": Value::Null,
        "rules": Value::Null, "evidence": Value::Null, "output": Value::Null,
        "capsule": Value::Null, "exit_code": code,
        "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    if argv.is_empty() {
        return Some(cli_err("missing_action", "action"));
    }
    if argv[0] == "-h" || (argv[0].len() >= 3 && "--help".starts_with(argv[0])) {
        return Some(cli_reply("help", 0, None, None));
    }
    let action = argv[0];
    let flags = match action {
        "refresh" => REFRESH_FLAGS,
        "check" => CHECK_FLAGS,
        _ => return Some(cli_err("invalid_action", action)),
    };
    let (mut project, mut rules, mut evidence) = (None, None, None);
    let (mut output, mut capsule) = (None, None);
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 1usize);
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
        match match_sub_flag(name, flags) {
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
                    "--rules" => rules = Some(value),
                    "--evidence" => evidence = Some(value),
                    "--output" => output = Some(value),
                    "--capsule" => capsule = Some(value),
                    _ => {}
                }
            }
            None => extras.push(token),
        }
    }
    let mut missing = Vec::new();
    if project.is_none() {
        missing.push("--project");
    }
    if rules.is_none() {
        missing.push("--rules");
    }
    if evidence.is_none() {
        missing.push("--evidence");
    }
    if !missing.is_empty() {
        return Some(cli_err("missing_required", &missing.join(", ")));
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok", "action": action, "project": project, "rules": rules,
        "evidence": evidence, "output": output, "capsule": capsule,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}

fn file_stem_posix(name: &str) -> &str {
    match name.rfind('.') {
        Some(idx) if idx > 0 => &name[..idx],
        _ => name,
    }
}

fn refresh_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "phase_plan" => {
            let evidence_name = obj.get("evidence_name")?.as_str()?;
            let output_matches_default = obj.get("output_matches_default")?.as_bool()?;
            let docs_available = obj.get("docs_available")?.as_bool()?;
            let ledger_valid = obj.get("ledger_valid")?.as_bool()?;
            let capsule_filename = if evidence_name == "preflight.json" {
                "execution-capsule.json".to_string()
            } else {
                format!("{}-execution-capsule.json", file_stem_posix(evidence_name))
            };
            let phase = if docs_available && ledger_valid {
                "ready"
            } else {
                "preflight"
            };
            let native_refresh_eligible =
                evidence_name == "preflight.json" && output_matches_default;
            Some(json!({
                "capsule_filename": capsule_filename,
                "phase": phase,
                "native_refresh_eligible": native_refresh_eligible,
            }))
        }
        "select_doc_record" => {
            let target = obj.get("target")?.as_str()?;
            let Some(records) = obj.get("records").and_then(Value::as_array) else {
                return Some(json!({"found": false, "record": Value::Null}));
            };
            for item in records {
                if let Some(row) = item.as_object() {
                    let path_ok = row.get("path").and_then(Value::as_str) == Some(target);
                    let size_ok = row.get("size_bytes").and_then(Value::as_u64).is_some();
                    let sha_ok = row
                        .get("sha256")
                        .and_then(Value::as_str)
                        .is_some_and(is_sha256);
                    if path_ok && size_ok && sha_ok {
                        return Some(json!({"found": true, "record": item}));
                    }
                }
            }
            Some(json!({"found": false, "record": Value::Null}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "capsule_policy_tests.rs"]
mod tests;
