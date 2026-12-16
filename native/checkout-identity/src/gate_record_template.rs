//! Owner: gate record fill-in template and remaining-gate summary rendering.
//! Allowed imports: serde_json, std collections, and private gate_record_hints submodule.
//! Forbidden imports: filesystem, shells, providers, or lifecycle state writes.
//! Callers/tests: agent_gate_record_template, agent_hook_gate_records; test_agent_gate_record_template.
//! Verification: focused Python adapter/parity tests and rustfmt --check.

#[path = "gate_record_hints.rs"]
mod hints;

use hints::GateRecordHints;
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

pub(super) struct GateRecordTemplate;

impl GateRecordTemplate {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "record_template" => Self::handle_record_template(obj),
            "remaining_requirements" => Self::handle_remaining_requirements(obj),
            "remaining_templates" => Self::handle_remaining_templates(obj),
            "value_hints" => GateRecordHints::value_hints(obj),
            "content_rejection_hints" => GateRecordHints::content_rejection_hints(obj),
            _ => None,
        }
    }

    fn handle_record_template(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 8 {
            return None;
        }
        let line = Self::render_record_template(
            obj.get("gate")?.as_str()?,
            obj.get("hook")?.as_str()?,
            &Self::string_vec(obj.get("extra_fields")?)?,
            obj.get("is_collaboration_gate")?.as_bool()?,
            &Self::string_vec(obj.get("field_names")?)?,
            &Self::string_vec(obj.get("retrospective_extra_fields")?)?,
            &Self::string_list_map(obj.get("enums")?)?,
        )?;
        Some(json!({ "line": line }))
    }

    fn handle_remaining_requirements(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 6 {
            return None;
        }
        let remaining = Self::string_vec(obj.get("remaining")?)?;
        let mut loaded = Self::string_vec(obj.get("loaded_skills")?)?;
        loaded.sort();
        let retro = Self::string_vec(obj.get("retrospective_extra_fields")?)?;
        let gate_fields = Self::string_list_map(obj.get("gate_fields")?)?;
        let gate_enums = Self::gate_enums_map(obj.get("gate_enums")?)?;
        let empty = HashMap::new();
        let mut lines = vec![format!(
            "Remaining route gates: {}",
            format_py_list(&remaining)
        )];
        for gate in &remaining {
            if let Some(msg) = not_recorded_message(gate) {
                lines.push(msg.to_string());
                continue;
            }
            let base = gate_fields.get(gate).map(Vec::as_slice).unwrap_or(&[]);
            let extra = if gate == "retrospective check" {
                retro.as_slice()
            } else {
                &[]
            };
            let names = dedup_names(&[base, extra]);
            if names.is_empty() {
                continue;
            }
            let enums = gate_enums.get(gate).unwrap_or(&empty);
            let rendered: Vec<String> = names
                .iter()
                .map(|name| {
                    if let Some(vals) = enums.get(name) {
                        format!("{name} ({})", vals.join("|"))
                    } else if gate == "retrospective check"
                        && name == "skills_checked"
                        && !loaded.is_empty()
                    {
                        format!("skills_checked (loaded: {})", loaded.join(", "))
                    } else if gate == "retrospective check" && name == "memory_decision" {
                        "memory_decision (stored|not_needed)".to_string()
                    } else {
                        name.clone()
                    }
                })
                .collect();
            let suffix = if gate == "tests" {
                " (or structured counts: executed, passed, failed, skipped, exit_code; passed>0, failed=0, exit_code=0 passes with some skipped)"
            } else {
                ""
            };
            lines.push(format!(
                "Required fields for {gate}: {}{suffix}",
                rendered.join(", ")
            ));
        }
        Some(json!({ "lines": lines }))
    }

    fn handle_remaining_templates(obj: &Map<String, Value>) -> Option<Value> {
        if obj.len() != 7 {
            return None;
        }
        let remaining = Self::string_vec(obj.get("remaining")?)?;
        let mut loaded = Self::string_vec(obj.get("loaded_skills")?)?;
        loaded.sort();
        let collab: HashSet<String> = Self::string_vec(obj.get("collaboration_gates")?)?
            .into_iter()
            .collect();
        let retro = Self::string_vec(obj.get("retrospective_extra_fields")?)?;
        let gate_fields = Self::string_list_map(obj.get("gate_fields")?)?;
        let gate_enums = Self::gate_enums_map(obj.get("gate_enums")?)?;
        let empty = HashMap::new();
        let mut lines = vec![format!(
            "Remaining route gates: {}",
            format_py_list(&remaining)
        )];
        let mut plan_hint_shown = false;
        for gate in &remaining {
            if collab.contains(gate) {
                if !std::mem::replace(&mut plan_hint_shown, true) {
                    lines.push(collab_template(gate));
                }
                continue;
            }
            if let Some(msg) = not_recorded_message(gate) {
                lines.push(msg.to_string());
                continue;
            }
            let base = gate_fields.get(gate).map(Vec::as_slice).unwrap_or(&[]);
            let enums = gate_enums.get(gate).unwrap_or(&empty);
            lines.push(Self::render_record_template(
                gate,
                "gate-batch",
                &[],
                false,
                base,
                &retro,
                enums,
            )?);
            if gate == "tests" {
                lines.push("tests: structured count fields executed, passed, failed, skipped, exit_code are accepted instead of or alongside result (passed>0, failed=0, exit_code=0 passes even with skipped>0; all skipped, failed>0, or nonzero exit_code fails)".to_string());
            }
            if gate == "retrospective check" && !loaded.is_empty() {
                lines.push(format!(
                    "retrospective check: skills_checked takes this run's loaded skills: {}",
                    loaded.join(", ")
                ));
            }
        }
        Some(json!({ "lines": lines }))
    }

    pub(super) fn render_record_template(
        gate: &str,
        hook: &str,
        extra_fields: &[String],
        is_collab: bool,
        field_names: &[String],
        retro_extra: &[String],
        enums: &HashMap<String, Vec<String>>,
    ) -> Option<String> {
        if is_collab {
            return Some(collab_template(gate));
        }
        let causal = if gate == "retrospective check" {
            retro_extra
        } else {
            &[]
        };
        let names = dedup_names(&[field_names, causal, extra_fields]);
        if hook == "gate" {
            let flags: Vec<String> = names
                .iter()
                .map(|n| format!("--field \"{n}={}\"", placeholder(gate, n, enums)))
                .collect();
            return Some(
                format!(
                    "fill-in template for {gate}: --gate-name \"{gate}\" {}",
                    flags.join(" ")
                )
                .trim_end()
                .to_string(),
            );
        }
        let mut fields = Map::new();
        for name in &names {
            fields.insert(name.clone(), Value::String(placeholder(gate, name, enums)));
        }
        let mut record = Map::new();
        record.insert("gate".to_string(), Value::String(gate.to_string()));
        record.insert("status".to_string(), Value::String("SUCCESS".to_string()));
        record.insert("fields".to_string(), Value::Object(fields));
        let encoded = serde_json::to_string(&Value::Object(record)).ok()?;
        Some(format!("fill-in template for {gate}: {encoded}"))
    }

    pub(super) fn string_vec(value: &Value) -> Option<Vec<String>> {
        value
            .as_array()?
            .iter()
            .map(|item| item.as_str().map(str::to_string))
            .collect()
    }

    pub(super) fn string_list_map(value: &Value) -> Option<HashMap<String, Vec<String>>> {
        value
            .as_object()?
            .iter()
            .map(|(k, v)| Some((k.clone(), Self::string_vec(v)?)))
            .collect()
    }

    pub(super) fn gate_enums_map(
        value: &Value,
    ) -> Option<HashMap<String, HashMap<String, Vec<String>>>> {
        value
            .as_object()?
            .iter()
            .map(|(g, inner)| Some((g.clone(), Self::string_list_map(inner)?)))
            .collect()
    }
}

fn not_recorded_message(gate: &str) -> Option<&'static str> {
    match gate {
        "review hook" => Some("review hook: the review hook records it; run review once after the gates before it"),
        "commit readiness" => Some("commit readiness: finish derives it from the current review while reviewed bytes are unchanged; record nothing"),
        _ => None,
    }
}

fn collab_template(gate: &str) -> String {
    format!("fill-in template for {gate}: gate-batch --from-plan validates the existing delegation plan and records its remaining role/scope/brief metadata; prepare the plan first. Worker delivery and execution require their own evidence.")
}

fn placeholder(gate: &str, name: &str, enums: &HashMap<String, Vec<String>>) -> String {
    if let Some(vals) = enums.get(name) {
        return format!("<{}>", vals.join("|"));
    }
    match (gate, name) {
        ("tests", "check") => "<command run>".to_string(),
        ("tests", "result") => "<observed result>".to_string(),
        ("retrospective check", "skills_checked") => "<canonical skill slugs this run loaded>".to_string(),
        ("retrospective check", "alignment_evidence") => "<agreed baseline, revisions/interventions, ticket and artifact/check references>".to_string(),
        ("retrospective check", "causal_assessment") => "<why aligned or first drift and missed detection; correction versus authorized evolution>".to_string(),
        ("retrospective check", "learning_decision") => "<actual repair artifact/check result or grounded no-change>".to_string(),
        ("retrospective check", "memory_decision") => "<stored|not_needed>".to_string(),
        ("retrospective check", "memory_reason") => "<verified reusable lesson or evidence-based reason no capture is needed>".to_string(),
        ("retrospective check", "memory_record") => "<id>:<digest>".to_string(),
        _ => format!("<{}>", name.replace('_', " ")),
    }
}

fn dedup_names(groups: &[&[String]]) -> Vec<String> {
    let mut seen = HashSet::new();
    groups
        .iter()
        .flat_map(|g| g.iter())
        .filter(|item| seen.insert((*item).clone()))
        .cloned()
        .collect()
}

fn format_py_list(items: &[String]) -> String {
    let rendered: Vec<String> = items
        .iter()
        .map(|value| {
            let q = if value.contains('\'') && !value.contains('"') {
                '"'
            } else {
                '\''
            };
            let mut out = String::with_capacity(value.len() + 2);
            out.push(q);
            for ch in value.chars() {
                match ch {
                    '\\' => out.push_str("\\\\"),
                    '\n' => out.push_str("\\n"),
                    '\r' => out.push_str("\\r"),
                    '\t' => out.push_str("\\t"),
                    c if c == q => {
                        out.push('\\');
                        out.push(c);
                    }
                    c => out.push(c),
                }
            }
            out.push(q);
            out
        })
        .collect();
    format!("[{}]", rendered.join(", "))
}
