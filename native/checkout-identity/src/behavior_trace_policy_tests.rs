use super::BehaviorTracePolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_required_options_abbreviations_choices_and_errors() {
    let ok = BehaviorTracePolicy::probe(
        "behavior-trace-cli-parse",
        &json!({"argv": ["--rev=rec.json", "--pro", "agy", "--cas", "case_1", "--nat", "/bin/moru"]}),
    )
    .expect("ok");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["review_record"], "rec.json");
    assert_eq!(ok["provider"], "agy");
    assert_eq!(ok["case_id"], "case_1");
    assert_eq!(ok["native_executable"], "/bin/moru");

    let bad_prov = BehaviorTracePolicy::probe(
        "behavior-trace-cli-parse",
        &json!({"argv": ["--review-record", "r", "--provider", "other", "--case-id", "c", "--native-executable", "n"]}),
    )
    .expect("bad provider");
    assert_eq!(bad_prov["error_kind"], "invalid_choice");
    assert_eq!(bad_prov["error_detail"], "--provider");

    let missing = BehaviorTracePolicy::probe(
        "behavior-trace-cli-parse",
        &json!({"argv": ["--provider", "codex"]}),
    )
    .expect("missing");
    assert_eq!(missing["error_kind"], "missing_required");
}

#[test]
fn validate_journal_and_normalize_export_enforce_receipt_and_schema_order() {
    let journal = json!({
        "phase": "finished",
        "runtime_path": "/bin/acp",
        "runtime_digest": "abc123",
        "status": "ok",
        "response": "private model response",
        "events": [
            {"event_type": "review.record_initialized"},
            {"event_type": "review.prompt_submitted"},
            {"event_type": "review.finished", "status": "ok"}
        ]
    });
    let valid = BehaviorTracePolicy::probe(
        "behavior-trace-validate-journal",
        &json!({"journal": journal}),
    )
    .expect("valid journal");
    assert_eq!(valid["valid"], true);
    assert_eq!(valid["event_count"], 3);
    assert_eq!(valid["final_status"], "ok");

    let leaked = BehaviorTracePolicy::probe(
        "behavior-trace-validate-journal",
        &json!({
            "journal": {
                "phase": "finished",
                "runtime_path": "x",
                "runtime_digest": "x",
                "status": "ok",
                "events": [{"event_type": "review.finished", "status": "ok", "content": "private"}]
            }
        }),
    )
    .expect("leaked content");
    assert_eq!(leaked["valid"], false);
    assert_eq!(leaked["error"], "review_event_schema_invalid");

    let normalized = BehaviorTracePolicy::probe(
        "behavior-trace-normalize-export",
        &json!({
            "input": {
                "schema_version": 1,
                "provider": "agy",
                "case_id": "durable_prompt_completion",
                "events": [
                    {"event_type": "review.record_initialized"},
                    {"event_type": "review.prompt_submitted"},
                    {"event_type": "review.finished", "status": "ok"}
                ]
            }
        }),
    )
    .expect("normalized");
    assert_eq!(normalized["valid"], true);
    assert_eq!(
        normalized["trace"]["runs"][0]["events"][0]["kind"],
        "durable_record_written"
    );
    assert_eq!(
        normalized["trace"]["runs"][0]["events"][2],
        json!({"kind": "final", "status": "ok"})
    );
}

#[test]
fn privacy_guard_blocks_forbidden_fields_and_classifies_api_errors() {
    let leaky = BehaviorTracePolicy::probe(
        "behavior-trace-privacy-guard",
        &json!({
            "mode": "outbound_payload",
            "payload": {
                "schema_version": 1,
                "provider": "agy",
                "case_id": "case_1",
                "events": [{"event_type": "review.finished", "status": "ok", "session_id": "secret"}]
            }
        }),
    )
    .expect("leaky");
    assert_eq!(leaky["safe"], false);
    assert_eq!(leaky["forbidden_keys"], json!(["session_id"]));

    let api_err = BehaviorTracePolicy::probe(
        "behavior-trace-privacy-guard",
        &json!({"mode": "api_error", "returncode": 65, "stdout": "review_receipt_mismatch", "stderr": "", "max_bytes": 4194304}),
    )
    .expect("api err");
    assert_eq!(api_err["action"], "raise_api_error");
    assert_eq!(api_err["error"], "review_receipt_mismatch");

    let uncertain = BehaviorTracePolicy::probe(
        "behavior-trace-privacy-guard",
        &json!({"mode": "api_error", "returncode": 65, "stdout": "review_receipt_mismatch", "stderr": "warn", "max_bytes": 4194304}),
    )
    .expect("uncertain");
    assert_eq!(uncertain["action"], "fallback");
}
