//! Owner: assemble finished and decision-needed HQ reports from selected values.
//! Allowed imports: HQ run ID selection, bounded HQ encoding, Python text and JSON.
//! Forbidden imports: filesystem, environment, clocks and providers.
//! Callers/tests: completion probe and HQ report finish and decision tests.
use super::{hq_report_encoding, hq_report_run_id::HqReportRunId};
use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::HashSet;

fn line(value: &Value) -> Option<String> {
    if value.is_null() {
        return Some(String::new());
    }
    Some(
        value
            .as_str()?
            .split(PythonText::whitespace)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" "),
    )
}

fn first(values: &[&Value], default: &str) -> Option<String> {
    for value in values {
        let text = line(value)?;
        if !text.is_empty() {
            return Some(text);
        }
    }
    Some(default.to_owned())
}

fn gate_label(value: &Value) -> Option<String> {
    match value.as_i64() {
        Some(0) => Some(String::new()),
        Some(gate) => Some(gate.to_string()),
        None => line(value),
    }
}

fn decision_text(value: &Value, default: &str) -> Option<String> {
    match value.as_bool() {
        Some(true) => Some("True".into()),
        Some(false) => Some(default.into()),
        None => first(&[value], default),
    }
}

fn finish(request: &Value, pre: &Value, env: &Value, payload: &mut Value) -> Option<()> {
    if let Some(reason) = request.get("failure") {
        payload["status"] = json!("failed");
        payload["result"] = json!("finish failed");
        payload["evidence"] = json!(reason.as_str()?);
        payload["decisionNeeded"] = json!("");
        return Some(());
    }
    let mut result = first(
        &[
            &env["MORU_HQ_RESULT"],
            &pre["hq_result"],
            &pre["request_intake"]["target_summary"],
        ],
        "",
    )?;
    if result.is_empty() {
        let command = line(&pre["route"]["command"])?;
        result = if command.is_empty() {
            "finish passed".into()
        } else {
            format!("finish passed ({command})")
        };
    }
    let mut evidence = line(&env["MORU_HQ_EVIDENCE"])?;
    if evidence.is_empty() {
        let mut seen = HashSet::new();
        let mut gates = Vec::new();
        for gate in request.get("gates")?.as_array()? {
            let gate = gate_label(gate)?;
            if !gate.is_empty() && seen.insert(gate.clone()) {
                gates.push(gate);
            }
        }
        evidence = if gates.is_empty() {
            "all required gates passed".into()
        } else {
            gates.join(", ")
        };
    }
    payload["status"] = json!("finished");
    payload["result"] = json!(result);
    payload["evidence"] = json!(evidence);
    payload["decisionNeeded"] = json!(first(
        &[&env["MORU_HQ_DECISION_NEEDED"], &pre["hq_decision_needed"]],
        ""
    )?);
    Some(())
}

fn decision_body(request: &Value, payload: &mut Value) -> Option<()> {
    let question = line(request.get("question")?)?;
    if question.is_empty() {
        return None;
    }
    let mut choices = Vec::new();
    for option in request.get("options")?.as_array()? {
        let option = line(option)?;
        if !option.is_empty() && choices.len() < 3 {
            choices.push(option.chars().take(60).collect::<String>());
        }
    }
    payload["status"] = json!("decision_needed");
    payload["result"] = json!(decision_text(
        request.get("result")?,
        "stopped before building on a contradiction"
    )?);
    payload["evidence"] = json!(decision_text(
        request.get("evidence")?,
        "contradiction found"
    )?);
    payload["decisionNeeded"] = json!(question);
    payload["decisionOptions"] = json!(choices);
    Some(())
}

pub(super) fn assemble(request: &Value, decision: bool) -> Option<Value> {
    let run = request.get("run_id")?.as_str()?;
    if !HqReportRunId::valid(run) {
        return None;
    }
    if let Some(source) = request.get("run_source") {
        if HqReportRunId::resolve(source)?.get("run_id")?.as_str()? != run {
            return None;
        }
    }
    let project = request.get("project_name")?.as_str()?;
    let env = request.get("env")?;
    env.as_object()?;
    let pre = if decision {
        &Value::Null
    } else {
        request.get("preflight")?
    };
    let mut payload = json!({
        "schema":1,"runId":run,
        "projectId":first(&[&env["MORU_HQ_PROJECT_ID"],&pre["hq_project_id"],&pre["project_id"]],project)?,
        "taskId":first(&[&env["MORU_HQ_TASK_ID"],&pre["hq_task_id"],&pre["task_id"],&pre["agent_run_id"]],run)?,
        "operatorLabel":first(&[&env["MORU_HQ_OPERATOR_LABEL"],&pre["hq_operator_label"],&pre["operator_label"]],"moru-core")?
    });
    if decision {
        decision_body(request, &mut payload)?;
    } else {
        pre.as_object()?;
        finish(request, pre, env, &mut payload)?;
    }
    payload["finishedAt"] = json!(request.get("finished_at")?.as_i64()?);
    loop {
        let result = hq_report_encoding::encode(&json!({"payload":payload,"max_bytes":500}))?;
        let encoded = result.get("encoded")?.as_str()?;
        if !decision || encoded.len() <= 500 {
            return Some(result);
        }
        // Drop the next option from the untrimmed report so the question keeps its floor.
        if payload["decisionOptions"].as_array_mut()?.pop().is_none() {
            return Some(json!({"skipped":true}));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn assembly_binds_run_to_the_first_selected_source() {
        let mut request = json!({
            "run_id": "run", "project_name": "project", "env": {}, "finished_at": 1,
            "preflight": {}, "gates": [], "question": "Which?", "options": [],
            "evidence": "", "result": ""
        });
        for decision in [false, true] {
            request.as_object_mut().unwrap().remove("run_source");
            let expected = assemble(&request, decision).unwrap();
            request["run_source"] = json!({
                "env_id": null, "preflight_id": " run ", "origin": null, "agent_id": null
            });
            assert_eq!(assemble(&request, decision), Some(expected));
            for first in [json!("other"), json!("../run"), json!(true)] {
                request["run_source"]["env_id"] = first;
                assert!(assemble(&request, decision).is_none());
            }
        }
    }

    #[test]
    fn failure_overrides_success_defaults() {
        let output = report(json!({"preflight": {}, "failure": "missing gate"}), false);
        assert_eq!(output["status"], "failed");
        assert_eq!(output["evidence"], "missing gate");
        assert_eq!(output["finishedAt"], 1);
    }

    fn report(fields: Value, decision: bool) -> Value {
        let mut request = json!({
            "run_id": "run", "project_name": "project", "env": {}, "finished_at": 1
        });
        request
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        let output = assemble(&request, decision).unwrap();
        serde_json::from_str(output["encoded"].as_str().unwrap()).unwrap()
    }

    #[test]
    fn finish_deduplicates_integer_gates_after_normalization() {
        let output = report(json!({"preflight": {}, "gates": [7, " 7 ", 0, -2]}), false);
        assert_eq!(output["evidence"], "7, -2");
    }

    #[test]
    fn decision_formats_true_and_uses_the_field_default_for_false() {
        let output = report(
            json!({"question": "Which?", "options": ["yes"], "evidence": true, "result": false}),
            true,
        );
        assert_eq!(output["evidence"], "True");
        assert_eq!(
            output["result"],
            "stopped before building on a contradiction"
        );
    }
}
