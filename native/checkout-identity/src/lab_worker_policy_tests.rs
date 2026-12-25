use super::*;

#[test]
fn context_policy_requires_all_app_session_vars() {
    let ok = LabWorkerPolicy::probe(
        "lab-worker-context-policy",
        &json!({
            "ade": " /usr/local/bin/moru-ade ",
            "project": "proj-1",
            "task": "task-1",
            "catalog": " /cat.sqlite ",
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));
    assert_eq!(ok["context"]["ade"], json!("/usr/local/bin/moru-ade"));
    assert_eq!(ok["context"]["catalog"], json!("/cat.sqlite"));

    let missing = LabWorkerPolicy::probe(
        "lab-worker-context-policy",
        &json!({"ade": "", "project": "p", "task": "  ", "catalog": ""}),
    )
    .unwrap();
    assert_eq!(missing["valid"], json!(false));
    assert_eq!(
        missing["error"],
        json!(
            "Not a Moru app session (missing MORU_ADE_BIN, MORU_TASK_ID); run the work directly."
        )
    );
}

#[test]
fn reuse_rank_scores_unicode_jaccard_and_prefers_exact_model_folder() {
    let sim = LabWorkerPolicy::probe(
        "lab-worker-reuse-rank",
        &json!({
            "mode": "similarity",
            "prompt": "모루 앱 빌드 확인 a",
            "earlier": ["모루 앱 렌더 확인"],
        }),
    )
    .unwrap();
    assert!((sim["score"].as_f64().unwrap() - 0.5).abs() < 1e-12);

    let best = LabWorkerPolicy::probe(
        "lab-worker-reuse-rank",
        &json!({
            "mode": "best_reusable",
            "prompt": "모루 앱 빌드 오류 수정",
            "model": "claude-opus",
            "folder": "/repo/app",
            "candidates": [
                {
                    "run_id": "run-sim-only",
                    "model": "other",
                    "folder": "/repo/app",
                    "prompts": ["모루 앱 빌드 오류 수정"],
                    "used_at": 200.0,
                },
                {
                    "run_id": "run-fit",
                    "model": "claude-opus",
                    "folder": "/repo/app",
                    "prompts": ["unrelated"],
                    "used_at": 100.0,
                },
            ],
        }),
    )
    .unwrap();
    assert_eq!(best["run_id"], json!("run-fit"));
}

#[test]
fn turn_policy_and_open_report_enforce_waiting_containment_and_notes() {
    let waiting = LabWorkerPolicy::probe(
        "lab-worker-turn-policy",
        &json!({
            "kind": "send_guard",
            "prompt": "continue",
            "has_session": true,
            "state": "waiting",
            "attention_text": "Allow Bash?",
        }),
    )
    .unwrap();
    assert_eq!(waiting["allowed"], json!(false));
    assert!(waiting["error"].as_str().unwrap().contains("(Allow Bash?)"));

    let outside = LabWorkerPolicy::probe(
        "lab-worker-turn-policy",
        &json!({
            "kind": "open_error",
            "folder": "/elsewhere/repo",
            "error_text": "moru-ade refused: The session folder must be the Project folder.",
        }),
    )
    .unwrap();
    assert_eq!(outside["rewritten"], json!(true));
    assert!(outside["error"]
        .as_str()
        .unwrap()
        .contains("/elsewhere/repo is not part of this session's Moru Project"));

    let reply = LabWorkerPolicy::probe(
        "lab-worker-turn-policy",
        &json!({
            "kind": "full_reply",
            "listed": "cut",
            "whole": "   ",
            "reply_truncated": true,
        }),
    )
    .unwrap();
    assert_eq!(reply, json!({"reply": "cut", "warn_truncated": false}));

    let open = LabWorkerPolicy::probe(
        "lab-worker-open-report",
        &json!({
            "run_id": "bg-1",
            "runtime": "codex",
            "conversation_id": Value::Null,
            "folder": "/repo",
            "state": "running",
            "resume_command": Value::Null,
        }),
    )
    .unwrap();
    assert_eq!(open["openedInApp"], json!(false));
    assert!(open["note"]
        .as_str()
        .unwrap()
        .contains("No conversationId recorded yet"));
}
