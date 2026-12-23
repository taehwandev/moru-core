//! owner: FinishGatePolicyBatch; allowed imports: FinishGateGuardRules, FinishGateDocRules, FinishGateLearningRules, finish_doc_gate_validator, finish_evidence_phrases, finish_gate_evidence, serde_json;
//! forbidden imports: filesystem writes, shells, providers, lifecycle authority;
//! callers/tests: agent_finish_gate_policy, test_finish_evidence_native_callers, test_agent_finish_gate_policy;
//! verification: single-pass finish-gate policy batch combining skip, doc, surface, and retrospective validators.

use super::finish_gate_doc_rules::FinishGateDocRules as Doc;
use super::finish_gate_guard_rules::FinishGateGuardRules as Guard;
use super::finish_gate_learning_rules::FinishGateLearningRules as Learn;
use serde_json::{json, Map, Value};

pub(super) struct FinishGatePolicyBatch;

impl FinishGatePolicyBatch {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        let gate_ev = obj.get("gate_evidence")?.as_object()?;
        let required = Learn::str_vec(obj.get("required_gates")?)?;
        let skip_allowed = Learn::str_vec(obj.get("skip_allowed_gates")?)?;
        let req_docs = Learn::opt_str_vec(obj.get("required_docs"))?;
        let allowed = Learn::opt_str_vec(obj.get("allowed_skill_ids"))?;
        let loaded = Learn::opt_str_vec(obj.get("loaded_skill_ids"))?;
        let contract = obj.get("retrospective_contract")?.as_str()?;
        let mem_contract = obj.get("project_memory_contract")?.as_str()?;
        let has_project = obj.get("has_project")?.as_bool()?;
        let include_by_gate = obj
            .get("include_by_gate")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let ev_for = |gate: &str| gate_ev.get(gate).and_then(Value::as_str).unwrap_or("");
        let (failures, store_ref) = Self::run_policy(
            &ev_for,
            &required,
            &skip_allowed,
            req_docs.as_deref(),
            allowed.as_deref(),
            loaded.as_deref(),
            contract,
            mem_contract,
            has_project,
        )?;
        let mut out = json!({ "failures": failures, "memory_store_check": store_ref });
        if obj.get("include_missing") == Some(&Value::Bool(true)) {
            let missing: Vec<_> = required
                .iter()
                .copied()
                .filter(|g| ev_for(g).is_empty())
                .collect();
            out["missing"] = json!(missing);
        }
        if obj.get("include_evidence") == Some(&Value::Bool(true)) {
            if let Some(rows) = evidence_rows(&required, gate_ev) {
                out["evidence_rows"] = rows;
            }
        }
        if obj.get("include_documentation") == Some(&Value::Bool(true))
            && required.contains(&"documentation")
        {
            let doc = super::finish_doc_gate_validator::validate(
                &json!({"evidence": ev_for("documentation")}),
            )?;
            out["documentation_failures"] = doc.get("failures")?.clone();
        }
        if let Some(fields) = obj.get("test_fields") {
            if !required.contains(&"tests") {
                return None;
            }
            let tests = super::finish_test_gate_validator::validate(
                &json!({"evidence": ev_for("tests"), "fields": fields}),
            )?;
            out["test_failures"] = tests.get("failures")?.clone();
        }
        if let Some(phrases) = obj.get("phrase_checks") {
            let mut groups = Map::new();
            for (gate, check) in phrases.as_object()? {
                let count = match gate.as_str() {
                    "ambiguity check" => 1,
                    "alignment brief" => 4,
                    _ => return None,
                };
                groups.insert(
                    gate.clone(),
                    super::finish_evidence_phrases::missing(check, count)?,
                );
            }
            out["phrase_checks"] = Value::Object(groups);
        }
        let repair = obj.get("include_by_gate_on_failure") == Some(&Value::Bool(true));
        if include_by_gate || (repair && has_failures(&out)) {
            let mut by_gate = Map::new();
            for &gate in &required {
                let single = [gate];
                let (gf, _) = Self::run_policy(
                    &ev_for,
                    &single,
                    &skip_allowed,
                    req_docs.as_deref(),
                    allowed.as_deref(),
                    loaded.as_deref(),
                    contract,
                    mem_contract,
                    has_project,
                )?;
                by_gate.insert(gate.to_owned(), json!(gf));
            }
            if let Some(details) = obj.get("detail_gates") {
                if add_details(&mut by_gate, details, &out).is_none() {
                    // Optional repair data must never discard the combined verdict.
                    return (!include_by_gate).then_some(out);
                }
                out["detail_gates"] = details.clone();
            }
            out.as_object_mut()?
                .insert("by_gate".into(), Value::Object(by_gate));
        }
        Some(out)
    }

    #[allow(clippy::too_many_arguments)]
    fn run_policy<'a>(
        ev_for: &dyn Fn(&str) -> &'a str,
        required: &[&str],
        skip_allowed: &[&str],
        req_docs: Option<&[&str]>,
        allowed: Option<&[&str]>,
        loaded: Option<&[&str]>,
        contract: &str,
        mem_contract: &str,
        has_project: bool,
    ) -> Option<(Vec<String>, Option<String>)> {
        let mut failures = Vec::new();
        let mut store_ref = None;
        let has = |g: &str| required.contains(&g);
        for &g in required {
            failures.extend(Guard::skip(g, ev_for(g), skip_allowed));
        }
        if has("documentation impact") {
            failures.extend(Doc::documentation_impact(ev_for("documentation impact")));
        }
        if has("source docs") {
            failures.extend(Doc::source_docs(ev_for("source docs"), req_docs));
        }
        if has("product route re-entry") {
            failures.extend(Guard::product_reentry(ev_for("product route re-entry")));
        }
        if has("retrospective check") {
            let (rf, sr) = Learn::retrospective(
                ev_for("retrospective check"),
                allowed,
                loaded,
                contract,
                mem_contract,
                has_project,
            );
            failures.extend(rf);
            store_ref = sr;
        }
        if has("work surface resolution") {
            failures.extend(Guard::surface(ev_for("work surface resolution"))?);
        }
        if has("source docs") && has("documentation impact") {
            failures.extend(Doc::source_to_artifact(
                ev_for("source docs"),
                ev_for("documentation impact"),
            ));
        }
        if has("PRD draft") {
            failures.extend(Guard::prd_draft(ev_for("PRD draft")));
        }
        if has("platform selection") {
            failures.extend(Guard::platform_selection(ev_for("platform selection")));
        }
        if has("review readiness") {
            failures.extend(Guard::review_readiness(ev_for("review readiness")));
        }
        Some((failures, store_ref))
    }
}

fn has_failures(out: &Value) -> bool {
    let nonempty = |row: &Value| row.as_array().is_some_and(|items| !items.is_empty());
    ["failures", "documentation_failures", "test_failures"]
        .iter()
        .any(|key| nonempty(&out[*key]))
        || out["evidence_rows"]["results"]
            .as_array()
            .is_some_and(|rows| rows.iter().any(nonempty))
}

fn add_details(by_gate: &mut Map<String, Value>, details: &Value, out: &Value) -> Option<()> {
    for name in Learn::str_vec(details)? {
        let extra = match name {
            "tests" => out.get("test_failures")?,
            "documentation" => out.get("documentation_failures")?,
            _ => {
                let rows = out.get("evidence_rows")?;
                let index = rows["gates"]
                    .as_array()?
                    .iter()
                    .position(|gate| gate.as_str() == Some(name))?;
                rows["results"].get(index)?
            }
        };
        by_gate
            .get_mut(name)?
            .as_array_mut()?
            .extend(extra.as_array()?.iter().cloned());
    }
    Some(())
}

// Keep the validator order independent of the order of gates in a route.
fn evidence_rows(required: &[&str], evidence: &Map<String, Value>) -> Option<Value> {
    let mut entries = Vec::new();
    let mut gates = Vec::new();
    for (gate, validator) in [
        ("cycle contract", "cycle_contract"),
        ("boundary plan", "boundary_plan"),
        ("multi-agent split decision", "multi_agent"),
        ("side-effect audit", "side_effect_audit"),
        ("agentic run state", "agentic_run_state"),
        ("roles", "multi_agent_roles"),
        ("write scopes", "multi_agent_write_scopes"),
        ("agent briefs", "multi_agent_briefs"),
        ("integration review", "multi_agent_integration_review"),
        ("workspace scope checkpoint", "workspace_scope_checkpoint"),
        ("scope expansion checkpoint", "workspace_scope_checkpoint"),
        ("cross-repo scope checkpoint", "workspace_scope_checkpoint"),
    ] {
        if required.contains(&gate) {
            let text = evidence.get(gate)?.as_str()?;
            if !text.is_empty() {
                entries.push(json!({"validator":validator,"evidence":text}));
                gates.push(gate);
            }
        }
    }
    let results = super::finish_gate_evidence::validate(&json!({"entries":entries}))?;
    Some(json!({"gates":gates,"results":results.get("results")?}))
}

#[cfg(test)]
#[test]
fn optional_repairs_use_evidence_rows_only_on_failure() {
    let mut input = json!({
        "required_gates": ["roles", "write scopes"],
        "gate_evidence": {"roles":"lead and worker", "write scopes":"owned source, forbidden tests"},
        "skip_allowed_gates": [], "retrospective_contract":"legacy", "project_memory_contract":"legacy",
        "has_project":true, "include_evidence":true, "include_by_gate_on_failure":true,
        "detail_gates":["roles", "write scopes"]
    });
    let passed = FinishGatePolicyBatch::evaluate(&input).unwrap();
    assert!(passed.get("by_gate").is_none());
    assert!(passed.get("detail_gates").is_none());
    input["gate_evidence"]["roles"] = json!("worker");
    let failed = FinishGatePolicyBatch::evaluate(&input).unwrap();
    assert_eq!(failed["failures"], json!([]));
    assert_eq!(
        failed["by_gate"]["roles"],
        failed["evidence_rows"]["results"][0]
    );
    assert_eq!(failed["by_gate"]["roles"].as_array().unwrap().len(), 1);
    assert_eq!(failed["by_gate"]["write scopes"], json!([]));
    assert_eq!(failed["detail_gates"], input["detail_gates"]);
    input["detail_gates"] = json!(["unknown"]);
    let incomplete = FinishGatePolicyBatch::evaluate(&input).unwrap();
    assert!(incomplete.get("by_gate").is_none());
    assert_eq!(incomplete["evidence_rows"], failed["evidence_rows"]);
    input["include_by_gate"] = json!(true);
    assert!(FinishGatePolicyBatch::evaluate(&input).is_none());
}

#[cfg(test)]
#[test]
fn optional_repairs_do_not_attribute_cross_gate_failures() {
    let input = json!({
        "required_gates": ["source docs", "documentation impact"],
        "gate_evidence": {"source docs":"none found", "documentation impact":"unchanged"},
        "skip_allowed_gates": [], "retrospective_contract":"legacy", "project_memory_contract":"legacy",
        "has_project":true, "include_by_gate_on_failure":true
    });
    let result = FinishGatePolicyBatch::evaluate(&input).unwrap();
    let cross = Doc::source_to_artifact("none found", "unchanged");
    assert_eq!(cross.len(), 1);
    assert!(result["failures"]
        .as_array()
        .unwrap()
        .contains(&json!(cross[0])));
    for gate in ["source docs", "documentation impact"] {
        assert!(!result["by_gate"][gate]
            .as_array()
            .unwrap()
            .contains(&json!(cross[0])));
    }
    assert!(has_failures(&json!({"test_failures":["test"]})));
    assert!(has_failures(&json!({"documentation_failures":["doc"]})));
}

#[cfg(test)]
#[test]
fn evidence_rows_skip_empty_and_ignore_route_order() {
    let evidence = json!({"roles":"missing","agent briefs":"","cycle contract":"partial"});
    let result = evidence_rows(
        &["roles", "agent briefs", "cycle contract"],
        evidence.as_object().unwrap(),
    )
    .unwrap();
    assert_eq!(result["gates"], json!(["cycle contract", "roles"]));
    assert_eq!(result["results"].as_array().unwrap().len(), 2);
}
