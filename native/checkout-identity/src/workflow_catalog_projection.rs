//! owner: workflow_catalog and local guided help pure bounded projections.
//! allowed imports: serde, serde_json, and stdlib collections.
//! forbidden imports: filesystem, network, process execution, routing authority, and state writes.
//! callers/tests: WorkflowQueryProcess, workflow.py, workflow_request.py, workflow_output.py; test_workflow_catalog_projection_native.py.
//! verification: focused Python DTO/fallback fixtures, Rust formatting check, and workflow validation.

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashSet};

#[path = "workflow_guided_sections.rs"]
mod guided_sections;

const MAX_CATALOG: usize = 256;
const MAX_CONCERNS: usize = 128;
const MAX_SLUG: usize = 128;

pub(super) fn project(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "catalog-supported-values" => supported_values(payload),
        "catalog-inferred-concern-note" => inferred_concern_note(payload),
        "guided-sections-markdown" => guided_sections::render(payload),
        _ => None,
    }
}

fn valid_slug(s: &str) -> bool {
    !s.is_empty() && s.len() <= MAX_SLUG && !s.chars().any(char::is_control)
}

fn backticks<'a>(items: impl IntoIterator<Item = &'a str>) -> String {
    items
        .into_iter()
        .map(|s| format!("`{s}`"))
        .collect::<Vec<_>>()
        .join(", ")
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SupportedValuesReq {
    commands: Vec<String>,
    platforms: Vec<String>,
    concerns: Vec<String>,
    platform_concerns: Vec<String>,
}

fn supported_values(payload: &Value) -> Option<Value> {
    let req: SupportedValuesReq = serde_json::from_value(payload.clone()).ok()?;
    for group in [
        &req.commands,
        &req.platforms,
        &req.concerns,
        &req.platform_concerns,
    ] {
        if group.len() > MAX_CATALOG || !group.iter().all(|s| valid_slug(s)) {
            return None;
        }
    }
    let commands: BTreeSet<&str> = req.commands.iter().map(String::as_str).collect();
    let platforms: BTreeSet<&str> = req.platforms.iter().map(String::as_str).collect();
    let concerns: BTreeSet<&str> = req
        .concerns
        .iter()
        .chain(&req.platform_concerns)
        .map(String::as_str)
        .collect();
    let mut lines = Vec::with_capacity(3 + commands.len() + platforms.len() + concerns.len());
    for (title, names) in [
        ("Commands:", commands),
        ("Platforms:", platforms),
        ("Concerns:", concerns),
    ] {
        lines.push(title.to_owned());
        lines.extend(names.into_iter().map(|name| format!("- {name}")));
    }
    Some(json!({"text": format!("{}\n", lines.join("\n"))}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InferredConcernReq {
    concerns: Vec<String>,
    risk_required: Vec<String>,
    execution_required: Vec<String>,
}

fn inferred_concern_note(payload: &Value) -> Option<Value> {
    let req: InferredConcernReq = serde_json::from_value(payload.clone()).ok()?;
    for group in [&req.concerns, &req.risk_required, &req.execution_required] {
        if group.len() > MAX_CONCERNS || !group.iter().all(|s| valid_slug(s)) {
            return None;
        }
    }
    let risk_set: HashSet<&str> = req.risk_required.iter().map(String::as_str).collect();
    let exec_set: HashSet<&str> = req.execution_required.iter().map(String::as_str).collect();
    let (mut risk, mut optional) = (Vec::new(), Vec::new());
    let (mut has_qa, mut has_blender) = (false, false);
    for concern in &req.concerns {
        let name = concern.as_str();
        has_qa |= name == "device-scenario-qa";
        has_blender |= name == "blender";
        if risk_set.contains(name) {
            risk.push(name);
        } else if !exec_set.contains(name) {
            optional.push(name);
        }
    }
    let mut notes = Vec::new();
    if has_qa {
        notes.push(
            "The requested device scenario execution requires the device scenario QA contract."
                .to_owned(),
        );
    }
    if has_blender {
        notes.push(
            "The requested Blender asset work requires the Blender asset pipeline card.".to_owned(),
        );
    }
    if !optional.is_empty() {
        notes.push(format!(
            "Inferred concern(s) from request keywords: {}. Their documents are on-demand references; pass `--concern <name>` when the task really touches one.",
            backticks(optional),
        ));
    }
    if !risk.is_empty() {
        notes.push(format!(
            "Inferred risk concern(s) from request keywords: {}. Their documents are required on inference alone, because a missed credential, permission, charge, or migration rule costs more than reading a card the task turns out not to need. Record in scope which of them does not apply rather than skipping it.",
            backticks(risk),
        ));
    }
    Some(json!({"note": notes.join(" ")}))
}
