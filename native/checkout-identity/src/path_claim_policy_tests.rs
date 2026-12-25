use super::PathClaimPolicy;
use serde_json::json;

#[test]
fn cli_parse_covers_all_subcommands_ambiguity_and_mutex_groups() {
    let claim = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({
            "argv": ["claim", "--pr", "/tmp/p", "--pa", "src/a.py", "--path=src/b.py", "--ttl", "60", "--wait", "1.5", "--ho", "s1"]
        }),
    )
    .expect("claim ok");
    assert_eq!(claim["status"], "ok");
    assert_eq!(claim["command"], "claim");
    assert_eq!(claim["project"], "/tmp/p");
    assert_eq!(claim["holder"], "s1");
    assert_eq!(claim["paths"], json!(["src/a.py", "src/b.py"]));
    assert_eq!(claim["ttl"], 60);
    assert_eq!(claim["wait"], 1.5);

    let ambig = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["claim", "--p", "/tmp/p"]}),
    )
    .expect("ambiguous --p");
    assert_eq!(ambig["error_kind"], "ambiguous_option");
    assert_eq!(ambig["error_detail"], "--p");

    let mutex = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["release", "--project", "/tmp/p", "--path", "a.py", "--all"]}),
    )
    .expect("mutex release");
    assert_eq!(mutex["error_kind"], "mutually_exclusive");

    let missing_group = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["release", "--project", "/tmp/p"]}),
    )
    .expect("missing group");
    assert_eq!(missing_group["error_kind"], "missing_required_group");

    let rec_missing = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["record", "--project", "/tmp/p"]}),
    )
    .expect("record missing files");
    assert_eq!(rec_missing["status"], "ok");
    assert_eq!(rec_missing["record_missing_target"], true);

    let rec_files = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["record", "--project", "/tmp/p", "--files", "a.ts", "b.ts"]}),
    )
    .expect("record files");
    assert_eq!(rec_files["files"], json!(["a.ts", "b.ts"]));
    assert_eq!(rec_files["record_missing_target"], false);

    let bad_ttl = PathClaimPolicy::probe(
        "path-claim-cli-parse",
        &json!({"argv": ["claim", "--project", "/tmp/p", "--path", "a", "--ttl", "abc"]}),
    )
    .expect("bad ttl");
    assert_eq!(bad_ttl["error_kind"], "invalid_int");
}

#[test]
fn overlap_classify_handles_boundaries_expiry_arbitration_and_release() {
    assert_eq!(
        PathClaimPolicy::probe(
            "path-claim-overlap-classify",
            &json!({"mode": "pair", "first": "src", "second": "src-old"})
        )
        .unwrap()["overlaps"],
        false
    );
    assert_eq!(
        PathClaimPolicy::probe(
            "path-claim-overlap-classify",
            &json!({"mode": "pair", "first": "src", "second": "src/a.py"})
        )
        .unwrap()["overlaps"],
        true
    );

    let conflicts = PathClaimPolicy::probe(
        "path-claim-overlap-classify",
        &json!({
            "mode": "conflicts",
            "claims": [
                {"path": "src/a.py", "holder": "other", "expires_epoch": 100.0},
                {"path": "src/b.py", "holder": "other", "expires_epoch": 200.0},
                {"path": "src/c.py", "holder": "me", "expires_epoch": 200.0},
                {"path": "src-old/d.py", "holder": "other", "expires_epoch": 200.0}
            ],
            "wanted": ["src"],
            "holder": "me",
            "now": 100.0
        }),
    )
    .expect("conflicts");
    assert_eq!(conflicts["expired_indices"], json!([0]));
    assert_eq!(conflicts["active_indices"], json!([1, 2, 3]));
    assert_eq!(conflicts["blocking_indices"], json!([1]));

    let arb = PathClaimPolicy::probe(
        "path-claim-overlap-classify",
        &json!({
            "mode": "arbitrate",
            "claims": [
                {"path": "src/a.py", "holder": "alpha", "since": "2026-01-01T00:00:00+00:00"},
                {"path": "src/b.py", "holder": "zulu", "since": "2026-01-01T00:00:00+00:00"},
                {"path": "src/c.py", "holder": "earlier"}
            ],
            "wanted": ["src"],
            "holder": "middle",
            "started": "2026-01-01T00:00:00+00:00"
        }),
    )
    .expect("arbitrate");
    assert_eq!(arb["blocking_indices"], json!([0, 1, 2]));
    assert_eq!(arb["lost_indices"], json!([0, 2]));

    let rel = PathClaimPolicy::probe(
        "path-claim-overlap-classify",
        &json!({
            "mode": "release_select",
            "claims": [
                {"path": "a.py", "holder": "me"},
                {"path": "b.py", "holder": "other"},
                {"path": "c.py", "holder": "other"}
            ],
            "paths": ["a.py", "b.py"],
            "holder": "me"
        }),
    )
    .expect("release select");
    assert_eq!(rel["owned_indices"], json!([0]));
    assert_eq!(rel["refused_indices"], json!([1]));
}

#[test]
fn lease_and_report_policies_cover_scan_rows_renewal_wait_and_formatting() {
    assert_eq!(
        PathClaimPolicy::probe(
            "path-claim-lease-policy",
            &json!({"mode": "scan_row_valid", "row": ["../evil.json", 123.0, "{}"]})
        )
        .unwrap()["valid"],
        false
    );
    assert_eq!(
        PathClaimPolicy::probe(
            "path-claim-lease-policy",
            &json!({"mode": "scan_row_valid", "row": ["abc.json", 123.0, "{}"]})
        )
        .unwrap()["valid"],
        true
    );

    let renew = PathClaimPolicy::probe(
        "path-claim-lease-policy",
        &json!({
            "mode": "renewal",
            "existing_holder": "me",
            "existing_since": "2026-01-01T00:00:00+00:00",
            "holder": "me",
            "now_iso": "2026-01-01T00:05:00+00:00",
            "expires_iso": "2026-01-01T00:35:00+00:00"
        }),
    )
    .expect("renew");
    assert_eq!(renew["allowed"], true);
    assert_eq!(renew["action"], "renew");
    assert_eq!(renew["since"], "2026-01-01T00:00:00+00:00");

    let denied = PathClaimPolicy::probe(
        "path-claim-lease-policy",
        &json!({
            "mode": "renewal",
            "existing_holder": "other",
            "existing_since": "2026-01-01T00:00:00+00:00",
            "holder": "me",
            "now_iso": "2026-01-01T00:05:00+00:00",
            "expires_iso": "2026-01-01T00:35:00+00:00"
        }),
    )
    .expect("conflict");
    assert_eq!(denied["allowed"], false);
    assert_eq!(denied["action"], "conflict");

    let wait = PathClaimPolicy::probe(
        "path-claim-lease-policy",
        &json!({
            "mode": "wait_step",
            "now": 100.0,
            "deadline": 100.02,
            "infinite_deadline": false,
            "interval_seconds": 1.0,
            "min_sleep_seconds": 0.05
        }),
    )
    .expect("wait step");
    assert_eq!(wait["timed_out"], false);
    assert_eq!(wait["use_native_wait"], true);
    assert_eq!(wait["sleep_seconds"], 0.05);

    let status = PathClaimPolicy::probe(
        "path-claim-report-format",
        &json!({
            "mode": "status",
            "claims": [
                {"path": "z.py", "holder": "b", "since": "t2", "expires": "e2"},
                {"path": "a.py", "holder": "a", "since": "t1", "expires": "e1"}
            ],
            "as_json": false
        }),
    )
    .expect("status");
    assert_eq!(status["sorted_indices"], json!([1, 0]));
    assert_eq!(
        status["lines"],
        json!([
            "held by a since t1: a.py (expires e1)",
            "held by b since t2: z.py (expires e2)"
        ])
    );
}
