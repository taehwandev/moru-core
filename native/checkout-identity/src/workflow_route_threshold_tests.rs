//! owner: threshold prose in the initial route contract batch.
//! allowed imports: route contract internals and serde_json.
//! forbidden imports: filesystem, subprocesses, providers and policy replicas.
//! callers/tests: workflow query dispatch and workflow_validate.py fixtures.
//! verification: scope, diagnostic order, shared sentences and isolated declines.
use super::{threshold_hits, HashMap, Route};
use serde_json::{json, Value};

const CLAIM: &str = "must not change finish status";

fn route(groups: Value) -> Value {
    json!({
        "gates": [], "expected_gates": [], "hooks": [], "expected_hooks": [],
        "review_required": false, "ledger": [],
        "retrospective": {
            "optional_hooks": ["a","b","c","d"], "evaluation_gate":"gate",
            "blocking_scope": "scope", "feedback":[true,true,"gate",true,"scope",true],
            "prose":groups
        }
    })
}

fn batch(routes: Value) -> Value {
    super::super::WorkflowQueryProcess::dispatch("route-initial-contracts", || {
        Some(json!({"routes":routes}))
    })
    .unwrap()["routes"]
        .take()
}

#[test]
fn notes_constraints_and_tasks_keep_source_order_across_phases() {
    let row = route(json!([
        ["ok", CLAIM],
        ["never changes finish"],
        [CLAIM],
        [],
        ["ok", CLAIM]
    ]));
    assert_eq!(
        batch(json!([row]))[0]["threshold"],
        json!([[0, 1, 0], [1, 0, 1], [2, 0, 0], [4, 1, 0]])
    );
}

#[test]
fn policy_order_takes_precedence_over_textual_order() {
    let row = route(json!([[
        "Never changes finish but MUST NOT CHANGE FINISH STATUS"
    ]]));
    assert_eq!(batch(json!([row]))[0]["threshold"], json!([[0, 0, 0]]));
}

#[test]
fn below_threshold_scope_is_local_to_one_sentence() {
    let row = route(json!([[
        "First observation never changes finish",
        "Below the recurrence threshold never changes finish",
        "At the threshold it never changes a successful finish",
        "Review does not change finish status"
    ]]));
    assert_eq!(
        batch(json!([row]))[0]["threshold"],
        json!([[0, 2, 2], [0, 3, 3]])
    );
}

#[test]
fn disabled_or_non_boolean_threshold_does_not_scan_claims() {
    for flag in [json!(false), json!(1), Value::Null] {
        let mut row = route(json!([[CLAIM]]));
        row["retrospective"]["feedback"][5] = flag;
        let result = batch(json!([row]));
        assert!(result[0].get("threshold").is_none());
        assert_eq!(result[0]["retrospective"], json!([0, 1, 2, 3, 9]));
    }
}

#[test]
fn unicode_decline_keeps_neighboring_reports_and_own_policy() {
    let valid = route(json!([[CLAIM]]));
    let result = batch(json!([valid, route(json!([["문서"]])), valid]));
    assert_eq!(result[0]["threshold"], json!([[0, 0, 0]]));
    assert!(result[1].get("threshold").is_none());
    assert_eq!(result[1]["retrospective"], json!([0, 1, 2, 3]));
    assert_eq!(result[0], result[2]);
}

#[test]
fn malformed_group_shapes_decline_only_the_optional_check() {
    for groups in [
        json!([]),
        json!([[], []]),
        json!([0]),
        json!([[true]]),
        json!(vec![json!([]); 259]),
    ] {
        let result = batch(json!([route(groups)]));
        assert!(result[0].get("threshold").is_none());
        assert_eq!(result[0]["gates_match"], true);
    }
}

#[test]
fn absent_extension_and_checked_empty_prose_are_distinct() {
    let mut old = route(json!([[]]));
    old["retrospective"]
        .as_object_mut()
        .unwrap()
        .remove("prose");
    let result = batch(json!([old, route(json!([[]]))]));
    assert!(result[0].get("threshold").is_none());
    assert_eq!(result[1]["threshold"], json!([]));
}

#[test]
fn sentence_count_is_bounded_before_deduplication() {
    let result = batch(json!([
        route(json!([vec![CLAIM; 128]])),
        route(json!([vec![CLAIM; 129]]))
    ]));
    assert_eq!(result[0]["threshold"].as_array().unwrap().len(), 128);
    assert!(result[1].get("threshold").is_none());
}

#[test]
fn oversized_claim_never_clears_a_previous_hit() {
    let result = batch(json!([
        route(json!([[CLAIM, "x".repeat(4096)]])),
        route(json!([[CLAIM, "x".repeat(4097)]]))
    ]));
    assert_eq!(result[0]["threshold"], json!([[0, 0, 0]]));
    assert!(result[1].get("threshold").is_none());
}

#[test]
fn request_memo_reuses_matches_and_non_matches_by_exact_text() {
    let first: Route = serde_json::from_value(route(json!([[CLAIM, CLAIM, "ok"]]))).unwrap();
    let second: Route = serde_json::from_value(route(json!([["ok", CLAIM]]))).unwrap();
    let mut memo = HashMap::new();
    assert_eq!(
        threshold_hits(&first, &mut memo),
        Some(json!([[0, 0, 0], [0, 1, 0]]))
    );
    assert_eq!(threshold_hits(&second, &mut memo), Some(json!([[0, 1, 0]])));
    assert_eq!(memo.len(), 2);
}
