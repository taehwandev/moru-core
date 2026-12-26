use super::*;

#[test]
fn selects_claim_and_acked_candidates_and_transitions_leases() {
    let res = MailboxDeliveryClaimPolicy::probe(
        "mailbox-delivery-claim-policy",
        &json!({
            "kind": "claim_select",
            "targeted_only": false,
            "current_moru_session": "sess-1",
            "current_session_id": "rt-1",
            "limit": 2,
            "already_claimed": 0,
            "candidates": [
                {
                    "index": 0, "message_id": "m0", "moru_session_id": "sess-2",
                    "sender": "hq", "dedupe_key": null, "lease_session_id": null,
                    "lease_state": null, "lease_live": false, "dedupe_acked": false,
                    "in_seen_ids": false, "in_seen_or_delivered_keys": false,
                },
                {
                    "index": 1, "message_id": "m1", "moru_session_id": "sess-1",
                    "sender": "hq", "dedupe_key": "hq:run:1", "lease_session_id": null,
                    "lease_state": null, "lease_live": false, "dedupe_acked": true,
                    "in_seen_ids": false, "in_seen_or_delivered_keys": false,
                },
                {
                    "index": 2, "message_id": "m2", "moru_session_id": "sess-1",
                    "sender": "hq", "dedupe_key": "hq:run:2", "lease_session_id": null,
                    "lease_state": null, "lease_live": false, "dedupe_acked": false,
                    "in_seen_ids": false, "in_seen_or_delivered_keys": false,
                },
                {
                    "index": 3, "message_id": "m3", "moru_session_id": "sess-1",
                    "sender": "hq", "dedupe_key": "hq:run:2", "lease_session_id": null,
                    "lease_state": null, "lease_live": false, "dedupe_acked": false,
                    "in_seen_ids": false, "in_seen_or_delivered_keys": false,
                },
            ],
        }),
    )
    .unwrap();
    assert_eq!(res["commit_acked_indices"], json!([1]));
    assert_eq!(res["claim_indices"], json!([2]));

    let trans = MailboxDeliveryClaimPolicy::probe(
        "mailbox-delivery-claim-policy",
        &json!({
            "kind": "lease_transition",
            "action": "retry_rejected",
            "lease_session_id": "rt-1",
            "lease_state": "delivered",
            "current_session_id": "rt-1",
        }),
    )
    .unwrap();
    assert_eq!(trans, json!({"update": true, "next_state": "claimed"}));
}
