use super::*;
use serde_json::json;

fn record() -> Value {
    PythonJson::parse(r#"{"phase":"finished","runtime_path":true,"runtime_digest":NaN,"status":"ok","events":[{"event_type":"review.record_initialized"},{"event_type":"review.finished","status":"ok"}],"response":"private"}"#).unwrap()
}

#[test]
fn normalizes_only_content_free_events_and_preserves_python_spacing() {
    let result = BehaviorReview::normalize(&record(), "agy", "case-1")
        .unwrap_or_else(|_| panic!("valid record rejected"));
    assert_eq!(BehaviorReview::python_spacing(&result).unwrap(), br#"{"schema_version": 1, "runs": [{"provider": "agy", "case_id": "case-1", "events": [{"kind": "durable_record_written"}, {"kind": "final", "status": "ok"}]}]}"#);
}

#[test]
fn trace_separators_leave_quoted_punctuation_and_empty_containers_alone() {
    let input = json!({"z:,": [[], {}, {"key": "a,b:c\"\\\n"}], "a": [false, null, 1]});
    assert_eq!(
        BehaviorReview::python_spacing(&input).unwrap(),
        br#"{"z:,": [[], {}, {"key": "a,b:c\"\\\n"}], "a": [false, null, 1]}"#
    );
}

#[test]
fn rejects_receipt_mismatch_invalid_provider_and_invalid_case() {
    for (provider, case) in [("other", "case"), ("agy", ""), ("agy", "한글")] {
        assert!(matches!(
            BehaviorReview::normalize(&record(), provider, case),
            Err(Failure::Api("native_trace_rejected"))
        ));
    }
    let bad = PythonJson::parse(r#"{"phase":"finished","runtime_path":"x","runtime_digest":"x","status":"blocked","events":[{"event_type":"review.finished","status":"ok"}]}"#).unwrap();
    assert!(matches!(
        BehaviorReview::normalize(&bad, "agy", "case"),
        Err(Failure::Api("review_receipt_mismatch"))
    ));
}

#[test]
fn counts_python_ascii_escapes_and_default_separators() {
    let events = [
        Value::from(json!({"event_type": "한😃\x7f\n\"\\,:\x08\t\x0c\r\x01"})),
        Value::from(json!({"event_type": "review.finished", "status": "ok"})),
    ];
    let expected = br#"{"schema_version": 1, "provider": "agy", "case_id": "case", "events": [{"event_type": "\ud55c\ud83d\ude03\u007f\n\"\\,:\b\t\f\r\u0001"}, {"event_type": "review.finished", "status": "ok"}]}"#;
    assert_eq!(
        ascii_request_size("agy", "case", &events),
        Some(expected.len() as u64)
    );
}

#[test]
fn projected_size_precedes_normalizer_rejection_only_for_text_events() {
    let mut journal = json!({"phase":"finished", "runtime_path":"x", "runtime_digest":"x",
        "status":"ok", "events":[{"event_type": "한".repeat(700_000)},
                                  {"event_type":"review.prompt_submitted"},
                                  {"event_type":"review.finished","status":"ok"}]});
    assert!(matches!(
        BehaviorReview::normalize(&Value::from(journal.clone()), "agy", "case"),
        Err(Failure::Api("review_trace_too_large"))
    ));
    journal["events"][1]["status"] = json!(false);
    assert!(matches!(
        BehaviorReview::normalize(&Value::from(journal.clone()), "agy", "case"),
        Err(Failure::Invalid)
    ));
    journal["events"][2]["content"] = json!("private");
    assert!(matches!(
        BehaviorReview::normalize(&Value::from(journal.clone()), "agy", "case"),
        Err(Failure::Api("review_event_schema_invalid"))
    ));
    journal["status"] = json!("blocked");
    assert!(matches!(
        BehaviorReview::normalize(&Value::from(journal), "agy", "case"),
        Err(Failure::Api("review_receipt_mismatch"))
    ));
}

#[test]
fn journal_uses_the_shared_event_count_bound() {
    let mut events = vec![json!({"event_type":"review.prompt_submitted"}); 2047];
    events.push(json!({"event_type":"review.finished", "status":"ok"}));
    let mut journal = json!({"phase":"finished", "runtime_path":"x", "runtime_digest":"x",
        "status":"ok", "events":events});
    let result = BehaviorReview::normalize(&Value::from(journal.clone()), "agy", "case")
        .unwrap_or_else(|_| panic!("valid journal rejected"));
    let rows = result["runs"][0]["events"].as_array().unwrap();
    assert_eq!(rows.len(), 2048);
    assert_eq!(rows[2047], json!({"kind": "final", "status": "ok"}));
    let expected = [
        r#"{"schema_version": 1, "runs": [{"provider": "agy", "case_id": "case", "events": ["#,
        &r#"{"kind": "prompt_submitted"}, "#.repeat(2047),
        r#"{"kind": "final", "status": "ok"}]}]}"#,
    ]
    .concat();
    assert_eq!(
        BehaviorReview::python_spacing(&result).unwrap(),
        expected.as_bytes()
    );
    journal["events"]
        .as_array_mut()
        .unwrap()
        .insert(0, json!({"event_type":"review.prompt_submitted"}));
    assert!(matches!(
        BehaviorReview::normalize(&Value::from(journal), "agy", "case"),
        Err(Failure::Api("native_trace_rejected"))
    ));
}

#[test]
fn rejects_content_fields_before_projection() {
    let bad = PythonJson::parse(r#"{"phase":"finished","runtime_path":"x","runtime_digest":"x","status":"ok","events":[{"event_type":"review.finished","status":"ok","content":"private"}]}"#).unwrap();
    assert!(matches!(
        BehaviorReview::normalize(&bad, "agy", "case"),
        Err(Failure::Api("review_event_schema_invalid"))
    ));
}

#[test]
fn classifies_journal_errors_in_reference_order() {
    let mut journal = json!({"phase":"finished", "runtime_path":"x", "runtime_digest":"x",
        "status":"ok", "events":[]});
    assert!(matches!(
        BehaviorReview::verified_events(&Value::Null),
        Err(Failure::Api("review_evidence_incomplete"))
    ));
    assert!(matches!(
        BehaviorReview::verified_events(&Value::from(journal.clone())),
        Err(Failure::Api("review_receipt_mismatch"))
    ));
    journal["events"] = json!([{}, {"content":"private"},
        {"event_type":"review.finished", "status":"ok"}]);
    assert!(matches!(
        BehaviorReview::verified_events(&Value::from(journal.clone())),
        Err(Failure::Api("review_event_schema_invalid"))
    ));
    journal["status"] = json!(true);
    journal["events"][2]["status"] = json!(1);
    assert!(matches!(
        BehaviorReview::verified_events(&Value::from(journal)),
        Err(Failure::Invalid)
    ));
}
