//! owner: combined page finalization fixtures; allowed imports: page output probe and JSON;
//! forbidden imports: I/O, provider, network and browser;
//! callers/tests: page_verify_output unit tests and offline Python finalization cases;
//! verification: pointer priority, verdict metadata, row order and all-or-nothing rejection.

use super::probe;
use serde_json::{json, Value};

fn request(rows: Value) -> Value {
    json!({"mode":"finalized","rows":rows,"probed":false,"invisible_blockers":[]})
}

fn pointer() -> Value {
    request(json!([{"id":"input-reaches-controls","verdict":"pass","reason":"judge"}]))
}

#[test]
fn observer_mode_keeps_pointer_priority_and_full_visible_suffix() {
    let mut input = json!({"mode":"observer","items":[{"id":"other"},{"id":"input-reaches-controls"}],
        "observer_error":"界".repeat(371),"probed":true,"invisible_blockers":[]});
    let result = probe(&input).unwrap();
    assert_eq!(
        result["rows"][0]["reason"],
        format!("unverified: observer failed: {}", "界".repeat(371))
    );
    assert_eq!(result["rows"][0]["basis"], "unverified");
    assert_eq!(result["rows"][1]["verdict"], "pass");
    input["invisible_blockers"] = json!(["blocked"]);
    assert_eq!(probe(&input).unwrap()["rows"][1]["basis"], "contradicted");
    for error in [json!(""), json!("x".repeat(372)), json!(false)] {
        input["observer_error"] = error;
        assert!(probe(&input).is_none());
    }
}

#[test]
fn missing_pointer_evidence_overrides_judge_pass_before_normalizing() {
    assert_eq!(
        probe(&pointer()).unwrap(),
        json!({"rows":[{
            "id":"input-reaches-controls","verdict":"fail","basis":"unverified",
            "reason":"unverified: input was not probed"
        }]})
    );
}

#[test]
fn clear_pointer_supersedes_failure_without_losing_explicit_basis() {
    let mut input = pointer();
    input["probed"] = json!(true);
    input["rows"][0]["verdict"] = json!("fail");
    input["rows"][0]["basis"] = json!("unchecked");
    assert_eq!(
        probe(&input).unwrap()["rows"][0],
        json!({
            "id":"input-reaches-controls","verdict":"pass","basis":"unchecked",
            "reason":"no invisible element sat over the probed controls or scene"
        })
    );
}

#[test]
fn mobile_blockers_win_even_without_desktop_probes() {
    let mut input = pointer();
    input["invisible_blockers"] = json!(["mobile primary", "🧪".repeat(410)]);
    let result = probe(&input).unwrap();
    let row = &result["rows"][0];
    assert_eq!(row["verdict"], "fail");
    assert_eq!(row["basis"], "contradicted");
    assert_eq!(
        row["reason"],
        format!("mobile primary; {}", "🧪".repeat(384))
    );
}

#[test]
fn unobserved_reason_is_prefixed_once_and_clipped_by_character() {
    let input = request(
        json!([{"id":"x","verdict":"unobserved","basis":"unchecked","reason":"界".repeat(401)}]),
    );
    let result = probe(&input).unwrap();
    assert_eq!(result["rows"][0]["basis"], "unverified");
    assert_eq!(
        result["rows"][0]["reason"],
        format!("unverified: {}", "界".repeat(388))
    );
}

#[test]
fn duplicate_identifiers_keep_distinct_rows_in_original_order() {
    let input = request(json!([
        {"id":"x","verdict":"pass","reason":"first"},
        {"id":"y","verdict":"fail","basis":"unchecked","reason":"second"},
        {"id":"x","verdict":"fail","reason":"third"}
    ]));
    let result = probe(&input).unwrap();
    assert_eq!(
        result["rows"],
        json!([
            input["rows"][0], input["rows"][1],
            {"id":"x","verdict":"fail","basis":"contradicted","reason":"third"}
        ])
    );
}

#[test]
fn observer_failure_remains_detectable_after_finalization() {
    let input =
        request(json!([{"id":"a","verdict":"unobserved","reason":"observer failed: timeout"}]));
    let result = probe(&input).unwrap();
    let cli = probe(&json!({"mode":"cli","rows":result["rows"]})).unwrap();
    assert_eq!(cli["failed"], true);
    assert!(cli["summary"]
        .as_str()
        .unwrap()
        .contains("observer failed: timeout"));
}

#[test]
fn extra_checklist_metadata_declines_instead_of_echoing_it() {
    let mut input = pointer();
    input["rows"][0]["claim"] = json!("local");
    assert!(probe(&input).is_none());
}

#[test]
fn unsupported_verdict_or_reason_declines_the_entire_batch() {
    for row in [
        json!({"id":"x","verdict":"maybe","reason":"unknown"}),
        json!({"id":"x","verdict":"fail","reason":false}),
        json!({"id":"x","verdict":"fail","reason":"error","basis":null}),
    ] {
        let mut input = pointer();
        input["rows"].as_array_mut().unwrap().push(row);
        assert!(probe(&input).is_none());
    }
}

#[test]
fn malformed_pointer_facts_do_not_default_to_clear() {
    let mut input = pointer();
    input["probed"] = json!(1);
    assert!(probe(&input).is_none());
    input["probed"] = json!(true);
    input["invisible_blockers"] = json!([null]);
    assert!(probe(&input).is_none());
}

#[test]
fn empty_or_excessive_requests_are_declined() {
    let row = json!({"id":"a","verdict":"pass","reason":"ok"});
    assert!(probe(&request(json!([]))).is_none());
    assert!(probe(&request(Value::Array(vec![row.clone(); 128]))).is_some());
    assert!(probe(&request(Value::Array(vec![row; 129]))).is_none());
    assert!(probe(&request(
        json!([{"id":"a","verdict":"pass","reason":"x".repeat(400_000)}])
    ))
    .is_none());
}
