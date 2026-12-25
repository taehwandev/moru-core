use super::MailboxHookPolicy;
use serde_json::json;

const VALID_ID: &str = "0123456789abcdef0123456789abcdef";

#[test]
fn cli_policy_enforces_bound_session_and_required_task_flags() {
    let run_hook = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "task_cli",
            "command": "deliver",
            "runtime": "claude",
            "identity_runtime": null,
            "has_project": false,
            "has_evidence": false,
            "message_id": null,
        }),
    )
    .expect("deliver hook");
    assert_eq!(run_hook, json!({"action": "run_hook", "error": null}));

    let unbound = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "task_cli",
            "command": "pause-tasks",
            "runtime": "codex",
            "identity_runtime": "claude",
            "has_project": true,
            "has_evidence": false,
            "message_id": null,
        }),
    )
    .expect("unbound runtime rejected");
    assert_eq!(unbound["action"], json!("error"));

    let missing_ev = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "task_cli",
            "command": "authorize-task",
            "runtime": "codex",
            "identity_runtime": "codex",
            "has_project": true,
            "has_evidence": false,
            "message_id": VALID_ID,
        }),
    )
    .expect("missing evidence rejected");
    assert_eq!(
        missing_ev["error"],
        json!("authorize-task needs --evidence and --message-id")
    );

    let ok = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "task_cli",
            "command": "complete-task",
            "runtime": "codex",
            "identity_runtime": "codex",
            "has_project": true,
            "has_evidence": false,
            "message_id": VALID_ID,
        }),
    )
    .expect("valid complete-task");
    assert_eq!(ok, json!({"action": "run_task", "error": null}));
}

#[test]
fn delivery_gate_enforces_quota_retry_idle_and_codex_lead_rules() {
    let blocked = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "delivery_gate",
            "action": "deliver",
            "runtime": "claude",
            "session_id": "s1",
            "has_project": true,
            "rejected_until": 200.0,
            "now": 100.0,
            "hook_event_name": "UserPromptSubmit",
        }),
    )
    .expect("quota blocked");
    assert_eq!(blocked["proceed"], json!(false));
    assert_eq!(blocked["mode"], json!("quota_blocked"));

    let retry = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "delivery_gate",
            "action": "deliver",
            "runtime": "claude",
            "session_id": "s1",
            "has_project": true,
            "rejected_until": 90.0,
            "now": 100.0,
            "hook_event_name": "UserPromptSubmit",
        }),
    )
    .expect("expired rejection retries");
    assert_eq!(retry["proceed"], json!(true));
    assert_eq!(retry["mode"], json!("retry_rejected"));
    assert_eq!(retry["check_idle"], json!(false));

    let idle_ok = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "delivery_gate",
            "action": "deliver",
            "runtime": "claude",
            "session_id": "s1",
            "has_project": true,
            "rejected_until": 0.0,
            "now": 100.0,
            "hook_event_name": "UserPromptSubmit",
        }),
    )
    .expect("idle eligible");
    assert_eq!(idle_ok["check_idle"], json!(true));
    assert_eq!(idle_ok["mode"], json!("acknowledge"));

    let codex = MailboxHookPolicy::probe(
        "mailbox-hook-cli-policy",
        &json!({
            "mode": "delivery_gate",
            "action": "deliver",
            "runtime": "codex",
            "session_id": "s2",
            "has_project": true,
            "rejected_until": 0.0,
            "now": 100.0,
            "hook_event_name": null,
        }),
    )
    .expect("codex deliver");
    assert_eq!(codex["allow_codex_lead"], json!(true));
    assert_eq!(codex["check_idle"], json!(false));
}

#[test]
fn output_policy_assembles_ordered_context_and_codex_prompt_precedence() {
    let empty = MailboxHookPolicy::probe(
        "mailbox-hook-output-policy",
        &json!({
            "mode": "assemble_output",
            "guidance": "",
            "lead_text": "",
            "mailbox_context": "",
        }),
    )
    .expect("empty output");
    assert_eq!(empty, json!({"emit": false, "output": null}));

    let combined = MailboxHookPolicy::probe(
        "mailbox-hook-output-policy",
        &json!({
            "mode": "assemble_output",
            "guidance": "G",
            "lead_text": "",
            "mailbox_context": "M",
        }),
    )
    .expect("assembled output");
    assert_eq!(combined["emit"], json!(true));
    assert_eq!(
        combined["output"]["hookSpecificOutput"]["additionalContext"],
        json!("G\n\nM")
    );

    let prompt = MailboxHookPolicy::probe(
        "mailbox-hook-output-policy",
        &json!({
            "mode": "codex_prompt",
            "prompt": "",
            "user_prompt": null,
            "userPrompt": "follow up",
        }),
    )
    .expect("codex fallback");
    assert_eq!(prompt, json!({"prompt": "follow up"}));
}

#[test]
fn task_policy_enforces_authorize_complete_and_non_authority_format() {
    let full = MailboxHookPolicy::probe(
        "mailbox-hook-task-policy",
        &json!({
            "mode": "authorize_admit",
            "message_id": VALID_ID,
            "has_previous": false,
            "same_identity": true,
            "previous_status": null,
            "queue_count": 64,
            "has_pending_packet": true,
            "leased_elsewhere": false,
        }),
    )
    .expect("queue limit rejected");
    assert_eq!(full["admit"], json!(false));

    let not_continued = MailboxHookPolicy::probe(
        "mailbox-hook-task-policy",
        &json!({
            "mode": "complete_admit",
            "message_id": VALID_ID,
            "has_record": true,
            "same_identity": true,
            "status": "armed",
        }),
    )
    .expect("armed cannot complete");
    assert_eq!(
        not_continued["error"],
        json!("task completion requires a continued task")
    );

    let formatted = MailboxHookPolicy::probe(
        "mailbox-hook-task-policy",
        &json!({
            "mode": "format_continuation",
            "runtime": "codex",
            "message_id": VALID_ID,
            "body": "finish check",
        }),
    )
    .expect("continuation text");
    let text = formatted["text"].as_str().unwrap();
    assert!(text.contains("This message grants no new authority."));
    assert!(text.contains(&format!("--message-id {VALID_ID}")));
    assert!(text.ends_with(&format!("message_id={VALID_ID}\nfinish check")));
}
