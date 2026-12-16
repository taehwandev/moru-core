//! Owner: rejected gate value hints and batched content-rejection repair hints.
//! Allowed imports: serde_json, std collections, and parent GateRecordTemplate helpers.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: gate_record_template; test_agent_gate_record_template.
//! Verification: focused Python adapter/parity tests and rustfmt --check.

use super::GateRecordTemplate;
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

pub(super) struct GateRecordHints;

impl GateRecordHints {
    pub(super) fn value_hints(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 4 {
            return None;
        }
        let gate = obj.get("gate")?.as_str()?;
        let failures = GateRecordTemplate::string_vec(obj.get("failures")?)?;
        let loaded_skills = GateRecordTemplate::string_vec(obj.get("loaded_skills")?)?;
        Some(json!({ "hints": compute_value_hints(gate, &failures, &loaded_skills) }))
    }

    pub(super) fn content_rejection_hints(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 8 {
            return None;
        }
        let by_gate = gate_failure_pairs(obj.get("by_gate")?)?;
        let loaded_skills = GateRecordTemplate::string_vec(obj.get("loaded_skills")?)?;
        let hook = obj.get("hook")?.as_str()?;
        let collab: HashSet<String> =
            GateRecordTemplate::string_vec(obj.get("collaboration_gates")?)?
                .into_iter()
                .collect();
        let retro = GateRecordTemplate::string_vec(obj.get("retrospective_extra_fields")?)?;
        let gate_fields = GateRecordTemplate::string_list_map(obj.get("gate_fields")?)?;
        let gate_enums = GateRecordTemplate::gate_enums_map(obj.get("gate_enums")?)?;

        let empty = HashMap::new();
        let mut hints = Vec::new();
        for (gate, gate_failures) in &by_gate {
            if gate_failures.is_empty() {
                continue;
            }
            hints.extend(compute_value_hints(gate, gate_failures, &loaded_skills));
            let mut extra: Vec<String> = Vec::new();
            if gate == "retrospective check" {
                if gate_failures.iter().any(|t| t.contains("efficiency")) {
                    extra.push("efficiency".to_string());
                    extra.push("efficiency_evidence".to_string());
                    for name in [
                        "efficiency_cause",
                        "efficiency_reduction",
                        "efficiency_verification",
                    ] {
                        let spaced = name.replace('_', " ");
                        if gate_failures.iter().any(|t| t.contains(&spaced)) {
                            extra.push(name.to_string());
                        }
                    }
                }
                if gate_failures.iter().any(|t| t.contains("memory_record")) {
                    if gate_failures
                        .iter()
                        .any(|t| t == "memory_record must be absent for not_needed")
                    {
                        hints.push(
                            "retrospective check: remove fields.memory_record for not_needed; keep memory_reason"
                                .to_string(),
                        );
                    } else {
                        extra.push("memory_record".to_string());
                    }
                }
            }
            let base = gate_fields.get(gate).map(Vec::as_slice).unwrap_or(&[]);
            let enums = gate_enums.get(gate).unwrap_or(&empty);
            hints.push(GateRecordTemplate::render_record_template(
                gate,
                hook,
                &extra,
                collab.contains(gate),
                base,
                &retro,
                enums,
            )?);
        }
        Some(json!({ "hints": hints }))
    }
}

fn compute_value_hints(gate: &str, failures: &[String], loaded_skills: &[String]) -> Vec<String> {
    let text = failures.join(" ").to_lowercase();
    if gate == "tests" {
        return vec![
            "tests: put the falsifiable part in fields.result -- a count or exit status such as \"result\":\"1163 tests passed, 0 failures\" -- or pass structured counts executed/passed/failed/skipped/exit_code (passed>0, failed=0, exit_code=0), or the exact command in fields.check such as \"check\":\"python3 -m unittest discover -s tests\"".to_string(),
        ];
    }
    if gate != "retrospective check" {
        return Vec::new();
    }
    let mut hints = Vec::new();
    if text.contains("skill") {
        let skills = if loaded_skills.is_empty() {
            "agent_operating_skill".to_string()
        } else {
            let mut sorted = loaded_skills.to_vec();
            sorted.sort();
            sorted.join(", ")
        };
        hints.push(format!(
            "retrospective check: fields.skills_checked takes canonical slugs this run loaded, not paths, such as \"skills_checked\":\"{skills}\""
        ));
    }
    if text.contains("outcome") || text.contains("observation") {
        hints.push(
            "retrospective check: fields.outcome and fields.observation pair as \"no_reusable_gap\" + \"not_needed\", \"no_skill_used\" + \"not_needed\" (with \"skills_checked\":\"none\"), or \"reusable_gap\" + \"recorded\"".to_string(),
        );
    }
    if text.contains("learning decision") {
        hints.push(
            "retrospective check: fields.learning_decision must name the specific existing check/rule/owner kept (e.g. \"Keep existing <check/rule>; no reusable gap\"). A gap repaired in a hook, validator, test or code is \"no_reusable_gap\" + \"not_needed\" with the repaired owner and its test named (e.g. \"Repaired <owner> with <test>; no reusable skill gap\"). Use \"outcome\":\"reusable_gap\", \"observation\":\"recorded\" only when a skill document must change, with the repair summary".to_string(),
        );
    }
    if text.contains("efficiency") {
        hints.push(
            "retrospective check: fields.efficiency is \"no_waste\", \"unmeasured\" or \"improvement_needed\" and needs fields.efficiency_evidence such as \"efficiency_evidence\":\"<what was measured>\"; improvement_needed also needs efficiency_cause, efficiency_reduction and efficiency_verification".to_string(),
        );
    }
    hints
}

fn gate_failure_pairs(value: &Value) -> Option<Vec<(String, Vec<String>)>> {
    value
        .as_array()?
        .iter()
        .map(|item| {
            let pair = item.as_array()?;
            if pair.len() != 2 {
                return None;
            }
            Some((
                pair[0].as_str()?.to_string(),
                GateRecordTemplate::string_vec(&pair[1])?,
            ))
        })
        .collect()
}
