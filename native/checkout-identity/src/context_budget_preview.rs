//! owner: bounded context delivery selection; allowed imports: context_budget_policy, serde_json;
//! forbidden imports: filesystem, environment, process;
//! callers/tests: agent_context_budget.py, test_agent_context_budget_policy_native.py;
//! verification: focused context budget tests and rustfmt.

use super::context_budget_policy::ContextBudgetPolicy;
use serde_json::{json, Value};

const PLAN: &str = "context-budget-truncate-plan";

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let fit = ContextBudgetPolicy::probe(
        PLAN,
        &json!({
            "kind": "fit",
            "original_bytes": fields.get("original_bytes")?,
            "limit": fields.get("limit")?,
        }),
    )?;
    if fit.get("fits")?.as_bool()? {
        return (fields.len() == 2).then_some(fit);
    }
    if fields.len() != 4 || fields.contains_key("kind") {
        return None;
    }
    let mut input = payload.clone();
    input["kind"] = json!("abbreviate");
    let mut plan = ContextBudgetPolicy::probe(PLAN, &input)?;
    plan["fits"] = json!(false);
    Some(plan)
}
