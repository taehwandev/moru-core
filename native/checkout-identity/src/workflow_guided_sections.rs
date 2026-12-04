//! owner: bounded workflow Markdown section rendering.
//! allowed imports: serde, serde_json, and catalog Markdown backtick formatting.
//! forbidden imports: I/O, state writes, routing, policy evaluation, and workflow execution.
//! callers/tests: WorkflowQueryProcess and workflow_output; catalog projection fixtures.
//! verification: focused Python transport/fallback and Rust section order fixtures.

use super::backticks;
use serde::Deserialize;
use serde_json::{json, Value};

const MAX_ITEMS: usize = 64;
const MAX_SLUG: usize = 128;
const MAX_TEXT: usize = 1024;
const MAX_POLICY: usize = 512;

fn valid_line(s: &str, max: usize) -> bool {
    s.len() <= max && !s.contains(['\r', '\n'])
}

fn valid_lines(items: &[String], max_items: usize, max_len: usize) -> bool {
    items.len() <= max_items && items.iter().all(|s| valid_line(s, max_len))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct GuidedSections {
    skill_feedback: Option<SkillFeedbackReq>,
    parallel_execution: Option<ParallelExecutionReq>,
}

pub(super) fn render(payload: &Value) -> Option<Value> {
    let sections: GuidedSections = serde_json::from_value(payload.clone()).ok()?;
    let mut text = String::new();
    if let Some(policy) = sections.skill_feedback {
        text.push_str(&skill_feedback(policy)?);
    }
    if let Some(plan) = sections.parallel_execution {
        text.push_str(&parallel_execution(plan)?);
    }
    Some(json!({"text": text}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DelegationPolicyDto {
    mode: String,
    explicit_user_request_required: bool,
    minimum_independent_slices: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ParallelPhaseDto {
    id: String,
    mode: String,
    after: Vec<String>,
    gates: Vec<String>,
    tasks: Vec<String>,
    constraints: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ParallelExecutionReq {
    strategy: String,
    delegation_policy: DelegationPolicyDto,
    phases: Vec<ParallelPhaseDto>,
    notes: Vec<String>,
}

fn parallel_execution(req: ParallelExecutionReq) -> Option<String> {
    if !valid_line(&req.strategy, MAX_SLUG)
        || !valid_line(&req.delegation_policy.mode, MAX_SLUG)
        || req.phases.len() > MAX_ITEMS
        || !valid_lines(&req.notes, MAX_ITEMS, MAX_TEXT)
    {
        return None;
    }
    let explicit = if req.delegation_policy.explicit_user_request_required {
        "yes"
    } else {
        "no"
    };
    let mut lines = vec![
        "## Parallel Execution".to_owned(),
        format!("Strategy: `{}`", req.strategy),
        format!(
            "Delegation: `{}`; explicit user request required: `{explicit}`; minimum independent slices: `{}`",
            req.delegation_policy.mode, req.delegation_policy.minimum_independent_slices,
        ),
        String::new(),
    ];
    for phase in &req.phases {
        if !valid_line(&phase.id, MAX_SLUG)
            || !valid_line(&phase.mode, MAX_SLUG)
            || !valid_lines(&phase.after, MAX_ITEMS, MAX_SLUG)
            || !valid_lines(&phase.gates, MAX_ITEMS, MAX_SLUG)
            || !valid_lines(&phase.tasks, MAX_ITEMS, MAX_TEXT)
            || !valid_lines(&phase.constraints, MAX_ITEMS, MAX_TEXT)
        {
            return None;
        }
        let after = if phase.after.is_empty() {
            "`start`".to_owned()
        } else {
            backticks(phase.after.iter().map(String::as_str))
        };
        lines.push(format!(
            "- `{}` - mode: `{}`, after: {after}",
            phase.id, phase.mode
        ));
        if !phase.gates.is_empty() {
            lines.push(format!(
                "  gates: {}",
                backticks(phase.gates.iter().map(String::as_str))
            ));
        }
        lines.push(format!("  tasks: {}", phase.tasks.join("; ")));
        lines.push(format!("  constraints: {}", phase.constraints.join("; ")));
    }
    if !req.notes.is_empty() {
        lines.push(String::new());
        lines.push("Parallel notes:".to_owned());
        lines.extend(req.notes.iter().map(|note| format!("- {note}")));
    }
    lines.push(String::new());
    Some(format!("{}\n", lines.join("\n")))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SkillFeedbackReq {
    mode: String,
    trigger: String,
    evaluation_required: bool,
    evaluation_gate: String,
    blocking: bool,
    threshold_followup_required: bool,
    candidate_threshold: u64,
    curation: String,
    review: String,
    write_policy: String,
    maintenance: String,
}

fn skill_feedback(req: SkillFeedbackReq) -> Option<String> {
    for field in [
        &req.mode,
        &req.trigger,
        &req.evaluation_gate,
        &req.curation,
        &req.review,
        &req.write_policy,
        &req.maintenance,
    ] {
        if !valid_line(field, MAX_POLICY) {
            return None;
        }
    }
    let lines = [
        "## Retrospective Check and Skill Learning".to_owned(),
        format!("- Mode: `{}`", req.mode),
        format!("- Trigger: `{}`", req.trigger),
        format!("- Evaluation required: `{}`", req.evaluation_required),
        format!("- Evaluation gate: `{}`", req.evaluation_gate),
        format!("- Observation follow-up blocking: `{}`", req.blocking),
        format!("- Current reusable-gap follow-up required: `{}`", req.threshold_followup_required),
        format!("- Same-closeout review threshold: `{}` occurrence", req.candidate_threshold),
        format!("- Curation: `{}`", req.curation),
        format!("- Review: `{}`", req.review),
        format!("- Write policy: `{}`", req.write_policy),
        format!("- Maintenance: `{}`", req.maintenance),
        "- A reusable gap requires same-closeout draft, review, and verified skill-document maintenance before finish; no gap leaves the canonical document unchanged.".to_owned(),
        String::new(),
    ];
    Some(format!("{}\n", lines.join("\n")))
}
