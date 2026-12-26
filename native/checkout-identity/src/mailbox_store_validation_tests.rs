use super::*;

#[test]
fn validates_v1_v2_packets_receipts_and_dedupe_records() {
    let mid = "1".repeat(32);
    let run_id = "2".repeat(32);
    let sha = "a".repeat(64);
    let v1 = MailboxStoreValidation::probe(
        "mailbox-store-packet-validate",
        &json!({
            "kind": "validate_v1_packet",
            "packet": {
                "schema_version": 1,
                "message_id": mid,
                "project_fingerprint": sha,
                "source_run_id": run_id,
                "evidence_fingerprint": sha,
                "sender": "codex",
                "recipient": "claude",
                "kind": "task",
                "body": "run checks",
                "created_at": "2026-01-01T00:00:00+00:00",
                "expires_at": "2026-01-01T01:00:00+00:00",
            },
            "expected_project_fingerprint": sha,
            "expected_run_id": run_id,
            "expected_recipient": "claude",
            "expected_message_id": mid,
            "lifetime_seconds": 3600.0,
        }),
    )
    .unwrap();
    assert_eq!(v1["ok"], json!(true));

    let v2_bad = MailboxStoreValidation::probe(
        "mailbox-store-packet-validate",
        &json!({
            "kind": "validate_v2_packet",
            "packet": {
                "schema_version": 2,
                "message_id": mid,
                "repository_id": "repo-1",
                "sender": "hq",
                "recipient": "claude",
                "kind": "result",
                "body": "done",
                "created_at": "2026-01-01T00:00:00+00:00",
                "expires_at": "2026-01-01T01:00:00+00:00",
            },
            "expected_repository_id": "repo-1",
            "expected_recipient": "claude",
            "expected_message_id": mid,
            "lifetime_seconds": 0.0,
        }),
    )
    .unwrap();
    assert_eq!(v2_bad["ok"], json!(false));
    assert!(v2_bad["error"].as_str().unwrap().contains("invalid TTL"));

    let dedupe = MailboxStoreValidation::probe(
        "mailbox-store-packet-validate",
        &json!({
            "kind": "dedupe_record_project",
            "sender": "HQ",
            "recipient": "agy",
            "moru_session_id": "Sess-1",
            "dedupe_key": "hq:run:123",
            "message_id": mid,
            "recorded_at": "2026-01-01T00:00:00+00:00",
            "expires_at": "2026-01-01T01:00:00+00:00",
            "state": "queued",
        }),
    )
    .unwrap();
    assert_eq!(dedupe["digest"].as_str().unwrap().len(), 64);
    assert_eq!(dedupe["record"]["recipient"], json!("antigravity"));
}
