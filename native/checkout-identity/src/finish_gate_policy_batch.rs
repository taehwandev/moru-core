//! owner: FinishGatePolicyBatch; allowed imports: FinishGateGuardRules, FinishGateDocRules, FinishGateLearningRules, finish_doc_gate_validator, finish_evidence_phrases, serde_json;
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
        if include_by_gate {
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
