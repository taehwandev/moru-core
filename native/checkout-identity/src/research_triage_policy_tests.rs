use super::*;

#[test]
fn cli_policy_validates_bounds_and_classifies_mode_and_paid_model() {
    let ok = ResearchTriagePolicy::probe(
        "triage-cli-policy",
        &json!({
            "model": "microsoft/microsoft-decision-1",
            "allowed_models": ["inception/mercury-decide:free", "microsoft/microsoft-decision-1"],
            "max_calls": 5,
            "ttl_hours": 12.0,
            "execute": true,
            "refresh": false,
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));
    assert_eq!(ok["mode"], json!("execute"));
    assert_eq!(ok["paid_model"], json!(true));
    assert_eq!(ok["ttl_seconds"], json!(43200.0));

    let bad_ttl = ResearchTriagePolicy::probe(
        "triage-cli-policy",
        &json!({
            "model": "inception/mercury-decide:free",
            "allowed_models": ["inception/mercury-decide:free"],
            "max_calls": 10,
            "ttl_hours": null,
            "execute": false,
            "refresh": false,
        }),
    )
    .unwrap();
    assert_eq!(bad_ttl["valid"], json!(false));
    assert_eq!(bad_ttl["error"], json!(CLI_BOUNDS_ERROR));
}

#[test]
fn item_gate_enforces_exact_reason_precedence_and_byte_boundary() {
    let miss = ResearchTriagePolicy::probe(
        "triage-item-gate",
        &json!({
            "has_cached": false, "execute": false, "has_api_key": true, "can_call": false,
            "calls": 0, "max_calls": 0, "request_bytes": null, "max_request_bytes": 24000,
        }),
    )
    .unwrap();
    assert_eq!(miss["reason"], json!("cache_miss"));

    let unavail = ResearchTriagePolicy::probe(
        "triage-item-gate",
        &json!({
            "has_cached": false, "execute": true, "has_api_key": true, "can_call": false,
            "calls": 1, "max_calls": 10, "request_bytes": null, "max_request_bytes": 24000,
        }),
    )
    .unwrap();
    assert_eq!(unavail["reason"], json!("provider_unavailable"));

    let exact_ok = ResearchTriagePolicy::probe(
        "triage-item-gate",
        &json!({
            "has_cached": false, "execute": true, "has_api_key": true, "can_call": true,
            "calls": 0, "max_calls": 1, "request_bytes": 24000, "max_request_bytes": 24000,
        }),
    )
    .unwrap();
    assert_eq!(exact_ok["action"], json!("call_provider"));

    let over = ResearchTriagePolicy::probe(
        "triage-item-gate",
        &json!({
            "has_cached": false, "execute": true, "has_api_key": true, "can_call": true,
            "calls": 0, "max_calls": 1, "request_bytes": 24001, "max_request_bytes": 24000,
        }),
    )
    .unwrap();
    assert_eq!(over["reason"], json!("request_too_large"));
}

#[test]
fn error_classify_and_report_assemble_preserve_circuit_breaker_and_ordering() {
    let rejected = ResearchTriagePolicy::probe(
        "triage-error-classify",
        &json!({"kind": "http_error", "http_status": 413}),
    )
    .unwrap();
    assert_eq!(rejected["reason"], json!("source_rejected"));
    assert_eq!(rejected["keep_can_call"], json!(true));

    let rate_limit = ResearchTriagePolicy::probe(
        "triage-error-classify",
        &json!({"kind": "http_error", "http_status": 429}),
    )
    .unwrap();
    assert_eq!(rate_limit["reason"], json!("provider_failed"));
    assert_eq!(rate_limit["keep_can_call"], json!(false));

    let report = ResearchTriagePolicy::probe(
        "triage-report-assemble",
        &json!({
            "model": "inception/mercury-decide:free",
            "network_calls": 2,
            "cache_hits": 1,
            "known_costs": 1,
            "cost_total": 0.002,
            "warnings": [],
            "rows": [
                ["opt-high", false, false, 0.9],
                ["unscored-a", false, true, 0.0],
                ["req-low", true, false, 0.1],
                ["opt-tie", false, false, 0.9],
            ],
        }),
    )
    .unwrap();
    assert_eq!(
        report["ranked_ids"],
        json!(["req-low", "unscored-a", "opt-high", "opt-tie"])
    );
    assert_eq!(report["unscored"], json!(1));
    assert_eq!(report["cost_complete"], json!(false));
    assert_eq!(report["new_reported_cost_usd"], json!(0.002));
}
