//! owner: initial route gate order, hook contract and ledger checks.
//! allowed imports: bounded JSON and prepared route data.
//! forbidden imports: file access, Git, network and workflow mutations.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: exact gate order, hook order and required flags, pristine ledger fields.
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    routes: Vec<Value>,
    #[serde(default)]
    partial: bool,
    // A malformed budget must not discard independent gate and ledger checks.
    budget: Option<Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Route {
    gates: Vec<String>,
    expected_gates: Vec<String>,
    hooks: Vec<(String, Option<bool>)>,
    expected_hooks: Vec<String>,
    review_required: bool,
    ledger: Vec<(String, String, LedgerField, LedgerField)>,
    #[serde(default)]
    sparse_ledger: bool,
    retrospective: Option<Retrospective>,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum LedgerField {
    Present(bool),
    Legacy(String),
}

impl LedgerField {
    fn present(&self) -> bool {
        match self {
            Self::Present(value) => *value,
            Self::Legacy(text) => !text.is_empty(),
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Retrospective {
    optional_hooks: [String; 4],
    feedback: [Value; 6],
    evaluation_gate: String,
    blocking_scope: String,
    // Validate the optional extension per route so unsupported text cannot
    // discard the other routes' hook, ledger or retrospective findings.
    prose: Option<Value>,
}

pub(crate) fn validate(input: Value) -> Option<Value> {
    let request: Request = serde_json::from_value(input).ok()?;
    if request.routes.len() > 64 {
        return None;
    }
    // Phrase keys borrow the route text until the whole batch is complete.
    let parsed: Vec<_> = request
        .routes
        .into_iter()
        .map(|row| serde_json::from_value::<Route>(row).ok())
        .collect();
    let mut routes = Vec::with_capacity(parsed.len());
    let mut phrases = HashMap::new();
    for input in &parsed {
        let checked = input.as_ref().and_then(|route| {
            let mut result = route.check()?;
            if let Some(hits) = threshold_hits(route, &mut phrases) {
                result["threshold"] = hits;
            }
            Some(result)
        });
        match checked {
            Some(row) => routes.push(row),
            None if request.partial => routes.push(Value::Null),
            None => return None,
        }
    }
    let mut result = json!({"routes": routes});
    if let Some(budget) = request.budget.as_ref().and_then(route_budget) {
        result["budget"] = budget;
    }
    Some(result)
}

// Route memberships are first-appearance ordinals. Each occurrence contributes,
// even when it names a path measured for a different route.
fn route_budget(input: &Value) -> Option<Value> {
    let uses = input.get("uses")?.as_array()?;
    let sizes = input.get("sizes")?.as_array()?;
    if input.as_object()?.len() != 2 || sizes.len() > 1024 || uses.is_empty() || uses.len() > 4096 {
        return None;
    }
    let mut totals = Vec::<u32>::with_capacity(sizes.len());
    for item in uses {
        let index = usize::try_from(item.as_u64()?).ok()?;
        let size = u32::try_from(sizes.get(index)?.as_u64()?).ok()?;
        if index == totals.len() {
            totals.push(size);
        } else {
            let total = totals.get_mut(index)?;
            *total = total.checked_add(size)?;
        }
    }
    if totals.len() != sizes.len() {
        return None;
    }
    super::doc_reading_budget::reading_budget(&json!({"sizes": totals}))
}

// Group zero is notes. Each subsequent pair is one phase's constraints and tasks.
// Keep sentence identity only for this request, preserving all source positions.
fn threshold_hits<'a>(route: &'a Route, phrases: &mut HashMap<&'a str, Value>) -> Option<Value> {
    let policy = route.retrospective.as_ref()?;
    if policy.feedback[5].as_bool() != Some(true) {
        return None;
    }
    let groups = policy.prose.as_ref()?.as_array()?;
    if groups.len() > 257 || groups.len() % 2 != 1 {
        return None;
    }
    let mut locations = Vec::new();
    let mut pending = Vec::new();
    let mut seen = HashSet::new();
    for (group, items) in groups.iter().enumerate() {
        let items = items.as_array()?;
        if locations.len() + items.len() > 128 {
            return None;
        }
        for (index, item) in items.iter().enumerate() {
            let text = item.as_str()?;
            locations.push((group, index, text));
            if !phrases.contains_key(text) && seen.insert(text) {
                pending.push(text);
            }
        }
    }
    if !pending.is_empty() {
        let reply = super::threshold_prose::validate(&json!({"texts": pending}))?;
        phrases.extend(
            pending
                .into_iter()
                .zip(reply["phrases"].as_array()?.iter().cloned()),
        );
    }
    let mut hits = Vec::new();
    for (group, index, text) in locations {
        let phrase = phrases.get(text)?;
        if !phrase.is_null() {
            hits.push(json!([group, index, phrase]));
        }
    }
    Some(Value::Array(hits))
}

#[cfg(test)]
#[path = "workflow_route_threshold_tests.rs"]
mod threshold_tests;

impl Route {
    fn check(&self) -> Option<Value> {
        if [
            self.gates.len(),
            self.expected_gates.len(),
            self.hooks.len(),
            self.expected_hooks.len(),
            self.ledger.len(),
        ]
        .into_iter()
        .any(|len| len > 128)
        {
            return None;
        }
        let required = |name: &str| {
            self.hooks
                .iter()
                .rev()
                .find(|hook| hook.0 == name)
                .and_then(|hook| hook.1)
        };
        let hooks_match = self
            .hooks
            .iter()
            .map(|hook| &hook.0)
            .eq(self.expected_hooks.iter());
        let flags = self.gates.iter().zip(&self.ledger).map(|(gate, item)| {
            u8::from(gate != &item.0)
                | (u8::from(item.1 != "not_started") << 1)
                | (u8::from(item.2.present()) << 2)
                | (u8::from(item.3.present()) << 3)
        });
        let ledger = if !self.sparse_ledger {
            json!(flags.collect::<Vec<_>>())
        } else if self.gates.len() != self.ledger.len() {
            json!({"length_mismatch": true, "issues": []})
        } else {
            let issues: Vec<_> = flags.enumerate().filter(|(_, mask)| *mask != 0).collect();
            json!({"length_mismatch": false, "issues": issues})
        };
        let mut result = json!({
            "gates_match": self.gates == self.expected_gates,
            "hooks": [hooks_match, required("start") == Some(true), required("finish") == Some(true),
                      required("review") == Some(self.review_required)],
            "ledger": ledger,
        });
        if let Some(policy) = &self.retrospective {
            let flags: Vec<_> = policy
                .optional_hooks
                .iter()
                .map(|name| required(name))
                .collect();
            let findings = super::retrospective_policy::validate(&json!({
                "optional_hooks": flags, "feedback": policy.feedback,
                "evaluation_gate": policy.evaluation_gate, "blocking_scope": policy.blocking_scope,
            }))?;
            result["retrospective"] = findings.get("invalid")?.clone();
        }
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn route() -> Value {
        json!({
            "gates": [], "expected_gates": [], "ledger": [], "review_required": true,
            "hooks": [["start",true],["review",true],["feedback",false],["curate",false],
                      ["audit",false],["maintenance",false],["finish",true]],
            "expected_hooks": ["start","review","feedback","curate","audit","maintenance","finish"],
            "retrospective": {
                "optional_hooks": ["feedback","curate","audit","maintenance"],
                "feedback": [true,true,"gate",true,"scope",true],
                "evaluation_gate": "gate", "blocking_scope": "scope"
            }
        })
    }

    fn batch(routes: Value) -> Option<Value> {
        super::super::WorkflowQueryProcess::dispatch("route-initial-contracts", || {
            Some(json!({"routes":routes}))
        })
    }

    #[test]
    fn mixed_routes_return_findings_only_for_enrolled_rows() {
        let mut plain = route();
        plain.as_object_mut().unwrap().remove("retrospective");
        let reply = batch(json!([plain, route()])).unwrap();
        assert!(reply["routes"][0].get("retrospective").is_none());
        assert_eq!(reply["routes"][1]["retrospective"], json!([]));
    }

    #[test]
    fn last_duplicate_hook_wins_independently_of_hook_order_failure() {
        let mut row = route();
        let hooks = row["hooks"].as_array_mut().unwrap();
        hooks.push(json!(["feedback", true]));
        hooks.push(json!(["curate", true]));
        hooks.push(json!(["curate", false]));
        let reply = batch(json!([row])).unwrap();
        assert_eq!(
            reply["routes"][0]["hooks"],
            json!([false, true, true, true])
        );
        assert_eq!(reply["routes"][0]["retrospective"], json!([0]));
    }

    #[test]
    fn missing_and_null_optional_hooks_fail_in_policy_order() {
        let mut row = route();
        row["hooks"][4][1] = Value::Null;
        row["hooks"].as_array_mut().unwrap().remove(2);
        let reply = batch(json!([row])).unwrap();
        assert_eq!(reply["routes"][0]["retrospective"], json!([0, 2]));
    }

    #[test]
    fn optional_hook_indices_follow_policy_names_not_hook_positions() {
        let mut row = route();
        row["hooks"][2][1] = json!(true);
        row["retrospective"]["optional_hooks"] =
            json!(["audit", "curate", "maintenance", "feedback"]);
        let reply = batch(json!([row])).unwrap();
        assert_eq!(reply["routes"][0]["retrospective"], json!([3]));
    }

    #[test]
    fn gate_and_scope_are_compared_against_each_rows_policy() {
        let mut changed = route();
        changed["retrospective"]["evaluation_gate"] = json!("different");
        changed["retrospective"]["blocking_scope"] = json!("different");
        let reply = batch(json!([route(), changed, route()])).unwrap();
        assert_eq!(reply["routes"][0]["retrospective"], json!([]));
        assert_eq!(reply["routes"][1]["retrospective"], json!([6, 8]));
        assert_eq!(reply["routes"][2]["retrospective"], json!([]));
    }

    #[test]
    fn numeric_feedback_is_not_boolean_and_text_checks_are_exact() {
        let mut row = route();
        row["retrospective"]["feedback"] = json!([1, 0, "Gate", 1, "scope ", false]);
        let reply = batch(json!([row])).unwrap();
        assert_eq!(
            reply["routes"][0]["retrospective"],
            json!([4, 5, 6, 7, 8, 9])
        );
    }

    #[test]
    fn partial_mode_preserves_positions_around_invalid_hooks() {
        let mut invalid = route();
        invalid["hooks"][2][1] = json!(0);
        let reply =
            validate(json!({"routes": [route(), invalid, route()], "partial": true})).unwrap();
        assert!(reply["routes"][0].is_object());
        assert!(reply["routes"][1].is_null());
        assert_eq!(reply["routes"][0], reply["routes"][2]);
    }

    #[test]
    fn numeric_hook_declines_before_any_partial_findings_escape() {
        let mut row = route();
        row["hooks"][2][1] = json!(0);
        assert!(batch(json!([route(), row])).is_none());
    }

    #[test]
    fn malformed_policy_shapes_decline_without_affecting_legacy_rows() {
        for (key, value) in [
            ("optional_hooks", json!(["feedback"])),
            ("feedback", json!([])),
            ("extra", json!(false)),
            ("blocking_scope", Value::Null),
        ] {
            let mut row = route();
            row["retrospective"][key] = value;
            assert!(batch(json!([row])).is_none());
        }
    }

    #[test]
    fn hook_and_ledger_findings_survive_feedback_errors() {
        let mut row = route();
        row["hooks"][1][1] = json!(false);
        row["retrospective"]["feedback"][5] = Value::Null;
        row["gates"] = json!(["x"]);
        row["ledger"] = json!([["x", "done", "", "evidence"]]);
        let reply = batch(json!([row])).unwrap();
        assert_eq!(
            reply["routes"][0],
            json!({
                "gates_match":false, "hooks":[true,true,true,false], "ledger":[10], "retrospective":[9]
            })
        );
    }

    #[test]
    fn extended_rows_keep_the_original_batch_limit() {
        assert!(batch(json!(vec![route(); 64])).is_some());
        assert!(batch(json!(vec![route(); 65])).is_none());
    }

    #[test]
    fn reports_all_three_contract_decisions_and_rejects_bad_flags() {
        let mut input = json!({"routes": [{
            "gates": ["unexpected"], "expected_gates": ["expected"],
            "hooks": [["review", false], ["start", true], ["finish", false]],
            "expected_hooks": ["start", "review", "finish"], "review_required": false,
            "ledger": [["wrong", "done", "signal", "evidence"]]
        }]});
        assert_eq!(
            validate(input.clone()),
            Some(json!({
                "routes": [{"gates_match": false, "hooks": [false, true, false, true], "ledger": [15]}]
            }))
        );
        input["routes"][0]["sparse_ledger"] = json!(true);
        assert_eq!(
            validate(input.clone()).unwrap()["routes"][0]["ledger"],
            json!({"length_mismatch": false, "issues": [[0, 15]]})
        );
        input["routes"][0]["ledger"] = json!([["wrong", "done", false, true]]);
        assert_eq!(
            validate(input.clone()).unwrap()["routes"][0]["ledger"]["issues"],
            json!([[0, 11]])
        );
        input["routes"][0]["ledger"] = json!([]);
        assert_eq!(
            validate(input.clone()).unwrap()["routes"][0]["ledger"],
            json!({"length_mismatch": true, "issues": []})
        );
        input["routes"][0]["hooks"][0][1] = json!(0);
        assert!(validate(input).is_none());
    }
}
