use super::*;

#[test]
fn validates_writable_scope_task_packet_completion_and_stop_readiness() {
    let ro = MailboxTaskBindingPolicy::probe(
        "mailbox-task-binding-policy",
        &json!({
            "kind": "admit_writable_scope",
            "read_only": true,
            "route_min_effect": "local_write",
            "envelope_schema_valid": true,
            "envelope_present": true,
            "envelope_has_failures": false,
            "effective_effect": "local_write",
        }),
    )
    .unwrap();
    assert_eq!(ro["ok"], json!(false));

    let run_id = "a".repeat(32);
    let expected_ev = format!(
        "{:x}",
        Sha256::digest(format!("{run_id}/preflight.json").as_bytes())
    );
    let ok_pkt = MailboxTaskBindingPolicy::probe(
        "mailbox-task-binding-policy",
        &json!({
            "kind": "validate_task_packet",
            "packet_kind": "task",
            "expired": false,
            "source_run_id": run_id,
            "evidence_fingerprint": expected_ev,
            "packet_request_fp": "req1",
            "binding_request_fp": "req1",
        }),
    )
    .unwrap();
    assert_eq!(ok_pkt["ok"], json!(true));

    let comp_bad = MailboxTaskBindingPolicy::probe(
        "mailbox-task-binding-policy",
        &json!({
            "kind": "validate_completion_binding",
            "evidence_relative": "abcd/preflight.json",
            "run_local_valid": true,
            "run_found": true,
            "run_id_matches": true,
            "run_state": "cancelled",
            "project_matches": true,
            "session_matches": true,
            "preflight_request_fp": "r1",
            "run_request_fp": "r1",
            "binding_request_fp": "r1",
        }),
    )
    .unwrap();
    assert_eq!(comp_bad["ok"], json!(false));
    assert!(comp_bad["error"].as_str().unwrap().contains("cancelled"));

    let stop = MailboxTaskBindingPolicy::probe(
        "mailbox-task-binding-policy",
        &json!({
            "kind": "stop_readiness",
            "stop_payload": {"stop_reason": "end_turn"},
            "review_approval_pending": false,
            "has_evidence": true,
            "independent_work": true,
            "continuation": {
                "phase": "acting",
                "has_remaining_work": true,
                "has_blockers": true,
                "has_mutation_pending": false,
            },
        }),
    )
    .unwrap();
    assert_eq!(stop, json!({"signal_ready": true, "ready": true}));
}
