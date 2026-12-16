//! owner: FinishRetrospectiveDefaultPolicy; allowed imports: serde_json and Rust stdlib;
//! forbidden imports: filesystem writes, shells, providers, lifecycle authority;
//! callers/tests: agent_finish_retrospective_default, test_agent_finish_retrospective_default;
//! verification: legacy default derivation eligibility, loaded skill extraction, and late-record JSON validation.

use serde_json::{json, Value};
use std::collections::BTreeSet;

const RETROSPECTIVE_GATE: &str = "retrospective check";
const ALWAYS_LOADED_SKILL: &str = "retrospective_learning";

pub(super) struct FinishRetrospectiveDefaultPolicy;

impl FinishRetrospectiveDefaultPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "derive_plan" => Self::derive_plan(obj),
            "validate_record" => Self::validate_record(obj),
            _ => None,
        }
    }

    fn derive_plan(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let route = obj.get("route")?.as_object()?;
        if route.contains_key("retrospective_contract") {
            return Some(json!({ "action": "skip" }));
        }
        let gates = route.get("gates").and_then(Value::as_array);
        let has_gate =
            gates.is_some_and(|items| items.iter().any(|g| g.as_str() == Some(RETROSPECTIVE_GATE)));
        if !has_gate {
            return Some(json!({ "action": "skip" }));
        }
        for key in [
            "evidence_gates",
            "failed_gates",
            "invalid_statuses",
            "missing_fields",
        ] {
            let items = obj.get(key)?.as_array()?;
            if items
                .iter()
                .any(|item| item.as_str() == Some(RETROSPECTIVE_GATE))
            {
                return Some(json!({ "action": "skip" }));
            }
        }
        let req_docs = obj.get("required_docs")?.as_array()?;
        let mut loaded = BTreeSet::new();
        for doc in req_docs {
            let raw = doc.as_str()?;
            if let Some(skill) = Self::skill_id_from_doc_path(raw) {
                loaded.insert(skill);
            }
        }
        let skills = if loaded.is_empty() {
            ALWAYS_LOADED_SKILL.to_owned()
        } else {
            loaded.into_iter().collect::<Vec<_>>().join(", ")
        };
        let evidence = format!(
            "skills checked: {skills}; outcome: no_reusable_gap; observation: not_needed; \
             derived at finish because the agent recorded no retrospective"
        );
        Some(json!({
            "action": "record",
            "gate": RETROSPECTIVE_GATE,
            "evidence": evidence,
            "fields": {
                "skills_checked": skills,
                "outcome": "no_reusable_gap",
                "observation": "not_needed",
            },
            "message": "retrospective check: derived at finish (no reusable gap recorded by the agent)",
        }))
    }

    fn validate_record(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let gates = obj.get("route_gates")?.as_array()?;
        let has_gate = gates.iter().any(|g| g.as_str() == Some(RETROSPECTIVE_GATE));
        if !has_gate {
            return Some(json!({ "ok": false, "error": "this route has no retrospective check" }));
        }
        let raw = obj.get("fields_json")?.as_str()?;
        let parsed: Value = serde_json::from_str(raw).ok()?;
        let Some(map) = parsed.as_object() else {
            return Some(json!({
                "ok": false,
                "error": "--retrospective-record expects a JSON object of retrospective gate fields",
            }));
        };
        if map.is_empty() {
            return Some(json!({
                "ok": false,
                "error": "--retrospective-record expects a JSON object of retrospective gate fields",
            }));
        }
        Some(json!({ "ok": true, "fields": parsed }))
    }

    fn skill_id_from_doc_path(raw: &str) -> Option<String> {
        let parts: Vec<&str> = raw.split(['/', '\\']).filter(|p| !p.is_empty()).collect();
        for (idx, part) in parts.iter().enumerate().take(parts.len().saturating_sub(1)) {
            if matches!(*part, "skills" | "llm-skills") {
                return Self::normalize_skill_id(parts[idx + 1]);
            }
        }
        None
    }

    fn normalize_skill_id(value: &str) -> Option<String> {
        let mut norm = value.trim().to_ascii_lowercase().replace('-', "_");
        if norm == "small_change" {
            norm = "agent_operating_skill".into();
        }
        let b = norm.as_bytes();
        ((2..=81).contains(&b.len())
            && b[0].is_ascii_lowercase()
            && b[1..]
                .iter()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'_'))
        .then_some(norm)
    }
}
