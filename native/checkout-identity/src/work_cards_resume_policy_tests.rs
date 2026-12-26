use super::*;
use serde_json::json;

const WORK_A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const WORK_B: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const SESSION: &str = "01a0f571-0366-7863-ba96-0a9aa4ddf9fc";

#[test]
fn resolve_session_binding_validates_direct_and_legacy_codex_uuids() {
    let direct = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({
            "kind": "resolve_session_binding",
            "card_runtime": "codex", "card_session_id": SESSION,
            "card_work_id": WORK_A, "card_run_id": "",
            "has_evidence": false, "evidence_work_id": null,
            "evidence_runtime": null, "evidence_session_id": null,
        }),
    )
    .unwrap();
    assert_eq!(direct, json!({"session_id": SESSION, "source": "direct"}));

    let rejected_flag = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({
            "kind": "resolve_session_binding",
            "card_runtime": "codex", "card_session_id": "--last",
            "card_work_id": WORK_A, "card_run_id": "",
            "has_evidence": false, "evidence_work_id": null,
            "evidence_runtime": null, "evidence_session_id": null,
        }),
    )
    .unwrap();
    assert_eq!(
        rejected_flag,
        json!({"session_id": "", "source": "rejected"})
    );

    let legacy_mismatch = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({
            "kind": "resolve_session_binding",
            "card_runtime": "", "card_session_id": "",
            "card_work_id": WORK_A, "card_run_id": WORK_A,
            "has_evidence": true, "evidence_work_id": WORK_B,
            "evidence_runtime": "codex", "evidence_session_id": SESSION,
        }),
    )
    .unwrap();
    assert_eq!(
        legacy_mismatch,
        json!({"session_id": "", "source": "work_id_mismatch"})
    );
}

#[test]
fn format_menu_parse_selection_and_build_launch_reject_bad_inputs() {
    let menu = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({
            "kind": "format_menu",
            "entries": [
                {"summary": "한글 작업", "state": "active", "updated_at": "2026-11-11T00:00:00", "session_id": SESSION},
                {"summary": "ignored", "state": "done", "updated_at": "2026-11-11", "session_id": "--last"},
            ],
        }),
    )
    .unwrap();
    assert_eq!(
        menu,
        json!({"valid": true, "error": "", "menu": [["1. 한글 작업 [active, 2026-11-11]", SESSION]]})
    );

    let sel = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({"kind": "parse_selection", "raw_selection": " 1 ", "option_count": 1, "sessions": [SESSION]}),
    )
    .unwrap();
    assert_eq!(
        sel,
        json!({"action": "select", "index": 0, "session_id": SESSION, "error": ""})
    );

    // Arabic-Indic digit must be rejected just like Python str.isascii().
    let bad_sel = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({"kind": "parse_selection", "raw_selection": "١", "option_count": 1, "sessions": [SESSION]}),
    )
    .unwrap();
    assert_eq!(bad_sel["action"], "error");

    let launch = WorkCardsResumePolicy::probe(
        "work-cards-resume-policy",
        &json!({"kind": "build_launch_command", "launcher": "/opt/bin/moru", "session_id": SESSION}),
    )
    .unwrap();
    assert_eq!(
        launch,
        json!({"valid": true, "argv": ["/opt/bin/moru", "codex", "--harness", "--", "resume", SESSION], "error": ""})
    );
}
