//! owner: NextActionCliGatePolicy; allowed imports: serde_json, std::collections::HashSet, crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_next_action.py, next_action_cli_gate_policy_tests.rs, test_agent_next_action_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_next_action_phase2_native tests.test_agent_next_action_policy_native tests.test_agent_next_action.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const NEXT_FLAGS: &[&str] = &["--help", "--project", "--evidence", "--format"];

pub(super) struct NextActionCliGatePolicy;

impl NextActionCliGatePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_cli" => validate_cli(obj),
            "build_gate_batch_command" => build_gate_batch_command(obj),
            "assemble_active_info" => assemble_active_info(obj),
            _ => None,
        }
    }
}

enum FlagMatch {
    Exact(&'static str),
    Ambiguous,
    None,
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = NEXT_FLAGS.iter().find(|&&f| f == name) {
        return FlagMatch::Exact(exact);
    }
    let mut matched = None;
    for &flag in NEXT_FLAGS {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    match matched {
        Some(f) => FlagMatch::Exact(f),
        None => FlagMatch::None,
    }
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status,
        "project": Value::Null,
        "evidence": Value::Null,
        "format": "markdown",
        "exit_code": code,
        "error_kind": kind,
        "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(obj: &Map<String, Value>) -> Option<Value> {
    let argv: Vec<&str> = obj
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    let mut project = match obj.get("default_project") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let mut evidence: Option<&str> = None;
    let mut format = "markdown";
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
    while idx < argv.len() {
        let tok = argv[idx];
        idx += 1;
        if after_dd || tok == "--" {
            after_dd = true;
            extras.push(tok);
            continue;
        }
        if tok == "-h" {
            return Some(cli_reply("help", 0, None, None));
        }
        if tok.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (name, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(k, v)| (k, Some(v)));
        match match_flag(name) {
            FlagMatch::Ambiguous => return Some(cli_err("ambiguous_option", name)),
            FlagMatch::None => extras.push(tok),
            FlagMatch::Exact("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", 0, None, None)
                });
            }
            FlagMatch::Exact(flag) => {
                let val = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                match flag {
                    "--project" => project = Some(val),
                    "--evidence" => evidence = Some(val),
                    "--format" => {
                        if !matches!(val, "markdown" | "json") {
                            return Some(cli_err("invalid_choice", val));
                        }
                        format = val;
                    }
                    _ => {}
                }
            }
        }
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok",
        "project": project,
        "evidence": evidence,
        "format": format,
        "exit_code": 0,
        "error_kind": Value::Null,
        "error_detail": Value::Null,
    }))
}

fn shlex_quote(token: &str) -> String {
    if token.is_empty() {
        return "''".to_owned();
    }
    let safe = token.bytes().all(|b| {
        b.is_ascii_alphanumeric()
            || matches!(
                b,
                b'_' | b'@' | b'%' | b'+' | b'=' | b':' | b',' | b'.' | b'/' | b'-'
            )
    });
    if safe {
        token.to_owned()
    } else {
        format!("'{}'", token.replace('\'', "'\"'\"'"))
    }
}

fn str_vec<'a>(value: &'a Value) -> Option<Vec<&'a str>> {
    value
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()
}

fn build_gate_batch_command(obj: &Map<String, Value>) -> Option<Value> {
    let launcher = obj.get("launcher")?.as_str()?;
    let project = obj.get("project")?.as_str()?;
    let evidence = obj.get("evidence_path")?.as_str()?;
    let gates = str_vec(obj.get("gates")?)?;
    let loaded_skills = str_vec(obj.get("loaded_skills")?)?;
    let gate_specs = obj.get("gate_specs")?.as_array()?;
    if gates.len() != gate_specs.len() {
        return None;
    }
    let mut parts: Vec<String> = Vec::with_capacity(gates.len());
    for (gate, spec_val) in gates.iter().zip(gate_specs.iter()) {
        let spec = spec_val.as_object()?;
        if spec.get("gate")?.as_str()? != *gate {
            return None;
        }
        let field_entries = spec.get("fields")?.as_array()?;
        let mut field_pairs: Vec<String> = Vec::with_capacity(field_entries.len());
        for entry in field_entries {
            let pair = entry.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            let name = pair[0].as_str()?;
            let mut placeholder = pair[1].as_str()?.to_owned();
            if *gate == "retrospective check"
                && name == "skills_checked"
                && !loaded_skills.is_empty()
            {
                placeholder = loaded_skills.join(", ");
            }
            let k_json = serde_json::to_string(name).ok()?;
            let v_json = serde_json::to_string(&placeholder).ok()?;
            field_pairs.push(format!("{k_json}:{v_json}"));
        }
        let g_json = serde_json::to_string(gate).ok()?;
        let rec = format!(
            "{{\"gate\":{g_json},\"status\":\"<SUCCESS or FAIL>\",\"fields\":{{{}}}}}",
            field_pairs.join(","),
        );
        parts.push(rec);
    }
    let serialized = format!("[{}]", parts.join(","));
    let command = format!(
        "{} gate-batch --project {} --evidence {} --gate-record '{}'",
        shlex_quote(launcher),
        shlex_quote(project),
        shlex_quote(evidence),
        serialized,
    );
    Some(json!({"command": command}))
}

fn assemble_active_info(obj: &Map<String, Value>) -> Option<Value> {
    let route_gates = str_vec(obj.get("route_gates")?)?;
    let recorded_list = str_vec(obj.get("recorded_gates")?)?;
    let reconciled = obj.get("reconciled")?.as_bool()?;
    let observed_complete = obj.get("observed_selection_complete")?.as_bool()?;
    let batch_status = match obj.get("batch_status") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) if s.is_empty() => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let mut template_lines: Vec<String> = str_vec(obj.get("template_lines")?)?
        .into_iter()
        .map(str::to_owned)
        .collect();
    let agent_run_id = obj.get("agent_run_id")?.as_str()?;
    let evidence_parent = obj.get("evidence_parent_name")?.as_str()?;

    let recorded: HashSet<&str> = recorded_list.into_iter().collect();
    let reopen_tests = reconciled && !observed_complete && route_gates.contains(&"tests");
    let remaining: Vec<&str> = route_gates
        .into_iter()
        .filter(|g| (reopen_tests && *g == "tests") || !recorded.contains(g))
        .collect();
    if let Some(status) = batch_status {
        template_lines.push(format!("Bounded verification batch: {status}"));
    }
    let run_id = if agent_run_id.is_empty() {
        evidence_parent
    } else {
        agent_run_id
    };
    let ready_for_finish = remaining.is_empty();
    Some(json!({
        "remaining_gates": remaining,
        "run_id": run_id,
        "template_lines": template_lines,
        "ready_for_finish": ready_for_finish,
    }))
}

#[cfg(test)]
#[path = "next_action_cli_gate_policy_tests.rs"]
mod tests;
