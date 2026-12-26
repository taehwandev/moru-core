//! Owner: offline finish report projections.
//! Allowed imports: JSON, collections, and local timing evidence reads.
//! Forbidden imports: providers, Git, state writers.
//! Callers/tests: completion probe, HQ finish, finish console and retrospective status.
//! Verification: focused Python adapter tests and rustfmt.

use serde_json::{json, Value};
use std::collections::HashSet;
use std::io::Read;

pub(super) fn probe(operation: &str, value: &Value) -> Option<Value> {
    match operation {
        "finish-console-report" => console(value),
        "finish-friction-report" => friction(value),
        "hq-finish-from-signals" => hq_finish(value),
        _ => None,
    }
}

fn signal(row: &Value) -> Option<(&str, &str)> {
    Some((row.get("gate")?.as_str()?, row.get("signal")?.as_str()?))
}

fn console(dto: &Value) -> Option<Value> {
    if dto.as_object()?.len() != 10 {
        return None;
    }
    let text = |key: &str| dto.get(key)?.as_str();
    let retrospective_required = dto.get("retrospective_required")?.as_bool()?;
    let required_gates = dto.get("required_gates")?.as_array()?;
    if !required_gates.iter().all(Value::is_string) {
        return None;
    }
    let signals = dto
        .get("signals")?
        .as_array()?
        .iter()
        .map(|row| {
            let (gate, kind) = signal(row)?;
            Some((gate, kind, row.get("status")?.as_str()?))
        })
        .collect::<Option<Vec<_>>>()?;
    let mut lines = vec![
        format!("Finish evidence: {}", text("path")?),
        format!("Required gates: {}", text("gates_repr")?),
        format!("VibeGuard overall: {}", text("overall")?),
        format!("Failure retrospective required: {}", retrospective_required),
    ];
    if !text("review_note")?.is_empty() {
        lines.push(format!("VibeGuard review note: {}", text("review_note")?));
    }
    if !text("diff_note")?.is_empty() {
        lines.push(format!("Git diff check skipped: {}", text("diff_note")?));
    }
    let has_signal = |gate: &str, kind: &str| {
        signals
            .iter()
            .any(|&(name, status, _)| name == gate && status == kind)
    };
    let retrospective = "retrospective check";
    let message = if !required_gates
        .iter()
        .any(|gate| gate.as_str() == Some(retrospective))
    {
        "not required by this run's route"
    } else if has_signal(retrospective, "SUCCESS") && !has_signal("gate evidence policy", "FAIL") {
        "recorded by the required `retrospective check` gate"
    } else {
        "required, no successful check recorded"
    };
    lines.push(format!("Closeout retrospective: {message}"));
    let lesson = dto.get("lesson")?;
    if !lesson.is_null() {
        let lesson = lesson.as_str()?;
        lines.push(format!("Retrospective lesson candidate: {lesson}"));
    }
    if !text("backlog")?.is_empty() {
        lines.push(text("backlog")?.to_owned());
    }
    lines.push("Gate signals:".into());
    for (gate, kind, status) in signals {
        let display = match kind {
            "SUCCESS" => "🐱🟢 SUCCESS",
            "FAIL" => "🐱🔴 FAIL",
            other => other,
        };
        lines.push(format!("- {display} | gate: {gate} | status: {status}"));
    }
    Some(json!({"lines": lines}))
}

fn hq_finish(value: &Value) -> Option<Value> {
    let mut request = value.clone();
    let rows = request.as_object_mut()?.remove("signals")?;
    let mut seen = HashSet::new();
    let mut gates = Vec::new();
    for row in rows.as_array()? {
        let (gate, kind) = signal(row)?;
        if kind == "SUCCESS" && !gate.is_empty() && seen.insert(gate) {
            gates.push(gate);
        }
    }
    request["gates"] = json!(gates);
    super::hq_report_assembly::assemble(&request, false)
}

fn friction(value: &Value) -> Option<Value> {
    if value.as_object()?.len() != 1 {
        return None;
    }
    let path = std::path::Path::new(value.get("path")?.as_str()?);
    if path.file_name()?.to_str()? != "timings.jsonl" || !path.is_file() {
        return None;
    }
    const LIMIT: u64 = 1024 * 1024;
    let mut text = String::new();
    std::fs::File::open(path)
        .ok()?
        .take(LIMIT + 1)
        .read_to_string(&mut text)
        .ok()?;
    if text.len() as u64 > LIMIT {
        return None;
    }
    let mut failures = 0;
    for line in text.replace("\r\n", "\n").replace('\r', "\n").lines() {
        let row: Value = serde_json::from_str(line).ok()?;
        failures += usize::from(row.get("status")?.as_str() == Some("FAIL"));
    }
    Some(json!({"failures": failures}))
}
