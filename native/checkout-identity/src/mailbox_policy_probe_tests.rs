use super::*;

#[test]
fn packet_build_validates_v1_v2_and_normalizes_runtimes() {
    let v1 = MailboxPolicyProbe::probe(
        "mailbox-packet-build",
        &json!({
            "schema_version": 1,
            "sender": "hq",
            "recipient": "AGY",
            "kind": "result",
            "body": "  done  ",
            "ttl_seconds": 3600,
            "moru_session_id": "sess-1",
            "dedupe_key": "hq:run:123",
            "message_id": "a".repeat(32),
            "created_at": "2026-01-01T00:00:00+00:00",
            "expires_at": "2026-01-01T01:00:00+00:00",
            "binding": {
                "project_fingerprint": "b".repeat(64),
                "source_run_id": "c".repeat(32),
                "evidence_fingerprint": "d".repeat(64),
            },
        }),
    )
    .unwrap();
    assert_eq!(v1["ok"], json!(true));
    assert_eq!(v1["packet"]["recipient"], json!("antigravity"));
    assert_eq!(v1["packet"]["body"], json!("done"));
    assert_eq!(v1["packet"]["moru_session_id"], json!("sess-1"));

    let bad_ttl = MailboxPolicyProbe::probe(
        "mailbox-packet-build",
        &json!({
            "schema_version": 2,
            "sender": "codex",
            "recipient": "claude",
            "kind": "review",
            "body": "hi",
            "ttl_seconds": 0,
            "moru_session_id": null,
            "dedupe_key": null,
            "message_id": "a".repeat(32),
            "created_at": "2026-01-01T00:00:00+00:00",
            "expires_at": "2026-01-01T01:00:00+00:00",
            "binding": {"repository_id": "repo-1"},
        }),
    )
    .unwrap();
    assert_eq!(bad_ttl["ok"], json!(false));
    assert!(bad_ttl["error"].as_str().unwrap().contains("TTL"));
}

#[test]
fn delivery_policy_enforces_lease_ack_and_hq_filter_invariants() {
    let held = MailboxPolicyProbe::probe(
        "mailbox-delivery-policy",
        &json!({
            "kind": "lease_match",
            "packet_moru_session": "SESS-A",
            "current_moru_session": "sess-a",
            "lease_session_id": "other-session",
            "current_session_id": "my-session",
            "lease_live": true,
        }),
    )
    .unwrap();
    assert_eq!(held["matches_moru_session"], json!(true));
    assert_eq!(held["leased_elsewhere"], json!(true));
    assert_eq!(held["held_elsewhere"], json!(true));

    let ack_foreign = MailboxPolicyProbe::probe(
        "mailbox-delivery-policy",
        &json!({
            "kind": "ack_decision",
            "in_pending": true,
            "lease_session_id": "other",
            "current_session_id": "mine",
            "lease_state": "delivered",
        }),
    )
    .unwrap();
    assert_eq!(ack_foreign["action"], json!("skip"));

    let ack_ok = MailboxPolicyProbe::probe(
        "mailbox-delivery-policy",
        &json!({
            "kind": "ack_decision",
            "in_pending": true,
            "lease_session_id": "mine",
            "current_session_id": "mine",
            "lease_state": "delivered",
        }),
    )
    .unwrap();
    assert_eq!(ack_ok["action"], json!("acknowledge"));

    let hq = MailboxPolicyProbe::probe(
        "mailbox-delivery-policy",
        &json!({
            "kind": "hq_result_filter",
            "sender": "hq",
            "dedupe_key": "hq:run:42",
            "packet_moru_session": "S1",
            "target_moru_session": "s1",
            "lease_live_delivered": false,
            "dedupe_acked": false,
        }),
    )
    .unwrap();
    assert_eq!(hq["include"], json!(true));
}

#[test]
fn dedupe_packets_and_cli_format_match_exact_contracts() {
    let deduped = MailboxPolicyProbe::probe(
        "mailbox-dedupe-packets",
        &json!({
            "packets": [
                {"message_id": "m1", "sender": "HQ", "moru_session_id": "S1", "dedupe_key": "k1"},
                {"message_id": "m1", "sender": "hq", "moru_session_id": "s1", "dedupe_key": "k2"},
                {"message_id": "m2", "sender": "hq", "moru_session_id": "s1", "dedupe_key": "k1"},
                {"message_id": "m3", "sender": "codex", "moru_session_id": null, "dedupe_key": null},
            ]
        }),
    )
    .unwrap();
    assert_eq!(deduped["keep_indices"], json!([0, 3]));

    let status_out = MailboxPolicyProbe::probe(
        "mailbox-cli-format",
        &json!({
            "command": "status",
            "data": {"runtime": "codex", "pending": 2, "expired": 1, "acked": 3, "rejected": 0},
        }),
    )
    .unwrap();
    assert_eq!(
        status_out["lines"],
        json!(["codex: pending=2 expired=1 acked=3 rejected=0"])
    );
}
