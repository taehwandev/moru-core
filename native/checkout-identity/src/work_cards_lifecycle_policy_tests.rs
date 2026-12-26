use super::*;
use serde_json::json;

const WORK_A: &str = "0123456789abcdef0123456789abcdef";
const RUN_B: &str = "fedcba9876543210fedcba9876543210";

#[test]
fn start_evidence_and_work_id_extract_match_python() {
    let payload = json!({
        "work": {"id": WORK_A},
        "runtime_session": {"runtime": "codex", "session_id": "s-1"},
    });
    let res = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({
            "kind": "start_evidence_extract",
            "payload": payload,
            "evidence_parent_name": RUN_B,
            "summary": "  task  ",
        }),
    )
    .unwrap();
    assert_eq!(res["valid"], true);
    assert_eq!(res["work_id"], WORK_A);
    assert_eq!(res["run_id"], RUN_B);
    assert_eq!(res["should_open"], true);
    assert_eq!(res["runtime"], "codex");
    assert_eq!(res["session_id"], "s-1");

    let bad = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({"kind": "extract_work_id", "payload": {"work": {"id": "bad"}}}),
    )
    .unwrap();
    assert_eq!(bad, json!({"valid": false, "error": "invalid work id"}));
}

#[test]
fn parse_registry_runs_preserves_null_type_error_and_last_wins() {
    let null_err = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({"kind": "parse_registry_runs", "payload": {"runs": null}}),
    )
    .unwrap();
    assert_eq!(null_err, json!({"type_error": true}));

    let parsed = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({
            "kind": "parse_registry_runs",
            "payload": {
                "runs": [
                    {"run_id": WORK_A, "state": "running"},
                    {"run_id": WORK_A, "state": "completed"},
                    {"run_id": RUN_B, "state": 0},
                ]
            }
        }),
    )
    .unwrap();
    assert_eq!(
        parsed,
        json!({"type_error": false, "runs": {WORK_A: "completed", RUN_B: ""}})
    );
}

#[test]
fn plan_schema_migration_and_normalize_rows() {
    let plan = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({
            "kind": "plan_schema_migration",
            "version": 1,
            "existing_columns": ["repo", "work_id", "run_id"],
        }),
    )
    .unwrap();
    assert_eq!(plan["valid"], true);
    assert_eq!(plan["missing_columns"], json!(["runtime", "session_id"]));

    let future = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({"kind": "plan_schema_migration", "version": 99, "existing_columns": []}),
    )
    .unwrap();
    assert_eq!(future["valid"], false);

    let norm = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({
            "kind": "normalize_list_rows",
            "rows": [{"repo": "secret", "work_id": WORK_A, "summary": "hi"}],
        }),
    )
    .unwrap();
    assert_eq!(
        norm["cards"][0],
        json!({"work_id": WORK_A, "summary": "hi", "run_id": "", "runtime": "", "session_id": ""})
    );
}

#[test]
fn cli_parse_enforces_option_boundaries() {
    let ok = WorkCardsLifecyclePolicy::probe(
        "work-cards-lifecycle-policy",
        &json!({"kind": "cli_parse", "argv": ["--project=--flag", "list", "--all", "--all"]}),
    )
    .unwrap();
    assert_eq!(
        ok,
        json!({"valid": true, "command": "list", "project": "--flag", "include_settled": true})
    );
    for bad in [
        json!(["--project", "--flag", "list"]),
        json!(["list", "--project=."]),
        json!(["list", "--all=false"]),
        json!(["--all", "list"]),
        json!(["close", WORK_A, "--state", "active"]),
    ] {
        let res = WorkCardsLifecyclePolicy::probe(
            "work-cards-lifecycle-policy",
            &json!({"kind": "cli_parse", "argv": bad}),
        )
        .unwrap();
        assert_eq!(res["valid"], false);
    }
}
