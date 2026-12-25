use super::PendingPublicationPolicy;
use serde_json::json;

#[test]
fn cli_validate_enforces_run_project_evidence_and_keep_reason_rules() {
    let ok_run = PendingPublicationPolicy::probe(
        "pending-publication-cli-validate",
        &json!({
            "action": "settle",
            "has_run": true,
            "run": "0123456789abcdef0123456789abcdef",
            "has_project": false,
            "has_evidence": false,
            "has_keep_reason": false,
        }),
    )
    .unwrap();
    assert_eq!(ok_run["valid"], true);

    let upper_run = PendingPublicationPolicy::probe(
        "pending-publication-cli-validate",
        &json!({
            "action": "settle",
            "has_run": true,
            "run": "0123456789ABCDEF0123456789abcdef",
            "has_project": false,
            "has_evidence": false,
            "has_keep_reason": false,
        }),
    )
    .unwrap();
    assert_eq!(upper_run["valid"], false);
    assert_eq!(
        upper_run["error"],
        "--run requires settle in the original checkout"
    );

    let keep_bad = PendingPublicationPolicy::probe(
        "pending-publication-cli-validate",
        &json!({
            "action": "settle",
            "has_run": false,
            "run": null,
            "has_project": true,
            "has_evidence": true,
            "has_keep_reason": true,
        }),
    )
    .unwrap();
    assert_eq!(keep_bad["valid"], false);
    assert_eq!(keep_bad["error"], "--keep-reason requires closeout");

    let no_proj = PendingPublicationPolicy::probe(
        "pending-publication-cli-validate",
        &json!({
            "action": "status",
            "has_run": false,
            "run": null,
            "has_project": false,
            "has_evidence": true,
            "has_keep_reason": false,
        }),
    )
    .unwrap();
    assert_eq!(no_proj["valid"], false);
    assert_eq!(
        no_proj["error"],
        "--project and --evidence are required without --run"
    );
}

#[test]
fn admission_policy_enforces_effect_ranks_and_push_integration_precheck() {
    let settle_denied = PendingPublicationPolicy::probe(
        "pending-publication-admission-policy",
        &json!({
            "mode": "settle",
            "checkpoint": "publication.push/origin/main",
            "admitted_effect": "git_write",
        }),
    )
    .unwrap();
    assert_eq!(settle_denied["allowed"], false);
    assert_eq!(settle_denied["kind"], "publication.push");

    let settle_ok = PendingPublicationPolicy::probe(
        "pending-publication-admission-policy",
        &json!({
            "mode": "settle_run",
            "checkpoint": "publication.pull-request/main",
            "declared_checkpoints": ["publication.pull-request/main"],
            "admitted_effect": "external_write",
        }),
    )
    .unwrap();
    assert_eq!(settle_ok["allowed"], true);

    let sha = "a".repeat(40);
    let precheck = PendingPublicationPolicy::probe(
        "pending-publication-admission-policy",
        &json!({
            "mode": "push_integrated_precheck",
            "owed": ["publication.push/origin/main"],
            "pending_checkpoints": ["publication.push/origin/main"],
            "reviewed_commit": sha,
            "source_branch": "feat/a",
            "current_branch": "feat/a",
            "current_head": sha,
        }),
    )
    .unwrap();
    assert_eq!(precheck["eligible"], true);
}

#[test]
fn external_block_and_closeout_policies_enforce_reason_bounds_and_retirement_guards() {
    let long_reason = "가".repeat(301);
    let too_long = PendingPublicationPolicy::probe(
        "pending-publication-external-block",
        &json!({
            "mode": "record",
            "reason": long_reason,
            "runtime": "codex",
            "in_completed_session": true,
            "record_present": true,
            "pending_checkpoints": ["publication.push"],
            "owed": ["publication.push"],
            "admitted_effect": "external_write",
        }),
    )
    .unwrap();
    assert_eq!(too_long["allowed"], false);

    let marker_ok = PendingPublicationPolicy::probe(
        "pending-publication-external-block",
        &json!({
            "mode": "check_marker",
            "owed": ["publication.push"],
            "expected_evidence_sha": "ev1",
            "expected_receipt_sha": "rc1",
            "marker": {
                "evidence_sha256": "ev1",
                "receipt_sha256": "rc1",
                "checkpoints": ["publication.push"],
                "reason": "remote 403",
            },
        }),
    )
    .unwrap();
    assert_eq!(marker_ok["valid"], true);

    let retire = PendingPublicationPolicy::probe(
        "pending-publication-closeout-policy",
        &json!({
            "mode": "closeout",
            "record_present": true,
            "record_problem": "",
            "has_outstanding": false,
            "has_proof": true,
            "has_retirement_debt": true,
            "primary_root": "/repo",
            "proof_root": "/repo",
            "keep_reason": null,
            "proof_remote": "origin",
            "proof_ref": "refs/heads/main",
        }),
    )
    .unwrap();
    assert_eq!(retire["action"], "retire");
    assert_eq!(retire["tracking_ref"], "refs/remotes/origin/main");

    let keep = PendingPublicationPolicy::probe(
        "pending-publication-closeout-policy",
        &json!({
            "mode": "closeout",
            "record_present": true,
            "record_problem": "",
            "has_outstanding": false,
            "has_proof": true,
            "has_retirement_debt": true,
            "primary_root": "/repo",
            "proof_root": "/repo",
            "keep_reason": "  keep\tfor   followup ",
            "proof_remote": "origin",
            "proof_ref": "refs/heads/main",
        }),
    )
    .unwrap();
    assert_eq!(keep["action"], "record_keep_reason");
    assert_eq!(keep["normalized_reason"], "keep for followup");

    let notice = PendingPublicationPolicy::probe(
        "pending-publication-closeout-policy",
        &json!({
            "mode": "retirement_notice",
            "marker_exists": false,
            "git_is_file": true,
            "record_present": true,
            "source_branch": "feat/x",
            "items": [
                {"checkpoint": "publication.integrate/main", "state": "observed"},
            ],
        }),
    )
    .unwrap();
    assert_eq!(notice["eligible"], true);
}
