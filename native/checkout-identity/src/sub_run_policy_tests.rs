use super::SubRunPolicy;
use serde_json::json;

#[test]
fn enforces_effect_ceilings_and_readonly_boundaries() {
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "effects", "isolation": "readonly", "requested_effect": null, "approved_effect": null})
        ),
        Some(
            json!({"valid": true, "error": null, "requested_effect": "read", "approved_effect": "read"})
        )
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "effects", "isolation": "readonly", "requested_effect": "local_write", "approved_effect": null})
        ),
        Some(json!({
            "valid": false,
            "error": "readonly sub run cannot request effect `local_write`",
            "requested_effect": null,
            "approved_effect": null,
        }))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "effects", "isolation": "worktree", "requested_effect": "local_write", "approved_effect": "git_write"})
        ),
        Some(json!({
            "valid": false,
            "error": "approved_effect `git_write` cannot widen requested_effect `local_write`",
            "requested_effect": null,
            "approved_effect": null,
        }))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "effects", "isolation": "worktree", "requested_effect": "git_write", "approved_effect": null})
        ),
        Some(json!({
            "valid": false,
            "error": "effect `git_write` requires explicit --approved-effect for this request",
            "requested_effect": null,
            "approved_effect": null,
        }))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "main_delivery", "has_inbox_id": true, "approved_effect": "git_write"})
        ),
        Some(json!({"valid": true, "error": null}))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-effects",
            &json!({"kind": "main_delivery", "has_inbox_id": false, "approved_effect": "git_write"})
        ),
        Some(json!({
            "valid": false,
            "error": "--approved-main-integration requires a linked inbox request and explicit git_write approval",
        }))
    );
}

#[test]
fn validates_start_parameters_and_readonly_downgrade() {
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-start",
            &json!({
                "runtime": "codex",
                "isolation": "worktree",
                "prompt_len": 12,
                "prompt_blank": false,
                "effort": "high",
                "model": "gpt-6.2-sol",
                "requested_effect": null,
                "approved_effect": null,
                "command": "review",
            })
        ),
        Some(json!({"valid": true, "error": null, "isolation": "readonly"}))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-validate-start",
            &json!({
                "runtime": "codex",
                "isolation": "worktree",
                "prompt_len": 12,
                "prompt_blank": false,
                "effort": null,
                "model": "BAD_MODEL",
                "requested_effect": null,
                "approved_effect": null,
                "command": null,
            })
        ),
        Some(json!({
            "valid": false,
            "error": "model must be a model id such as opus or gpt-6.2-sol",
            "isolation": "worktree",
        }))
    );
}

#[test]
fn evaluates_followup_eligibility_and_runtime_selection() {
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-followup-policy",
            &json!({
                "kind": "eligibility",
                "last": "hqrun-1",
                "state": "paused",
                "origin": "lead_sub",
                "usage_pause_true": true,
                "budget_exceeded": true,
                "has_usage_budget": false,
                "has_runtime": true,
            })
        ),
        Some(json!({"valid": true, "error": null, "warn_budget": true}))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-followup-policy",
            &json!({
                "kind": "runtime",
                "last": "hqrun-1",
                "requested_runtime": "codex",
                "status_session_id": null,
                "session_closed": true,
                "status_runtime": "claude",
                "original_runtime": "claude",
                "original_inbox_id": "leadreq-1",
                "original_isolation": "worktree",
            })
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "selection": {"runtime": "codex", "reassign": true},
        }))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-followup-policy",
            &json!({
                "kind": "runtime",
                "last": "hqrun-1",
                "requested_runtime": null,
                "status_session_id": "sess-1",
                "session_closed": true,
                "status_runtime": "claude",
                "original_runtime": "claude",
                "original_inbox_id": "leadreq-1",
                "original_isolation": "worktree",
            })
        ),
        Some(json!({
            "valid": false,
            "error": "run hqrun-1's session is closed; use followup --runtime for a fresh worker",
            "selection": null,
        }))
    );
}

#[test]
fn validates_intake_discuss_and_keep_reasons() {
    let long_title = "가".repeat(90);
    let taken = SubRunPolicy::probe(
        "sub-run-intake-discuss",
        &json!({"kind": "intake", "request": long_title, "title": null}),
    )
    .expect("intake");
    assert_eq!(taken["valid"], json!(true));
    let title = taken["title"].as_str().expect("title");
    assert_eq!(title.chars().count(), 80);
    assert!(title.ends_with('\u{2026}'));

    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-intake-discuss",
            &json!({
                "kind": "discuss",
                "runtimes": ["codex", "codex"],
                "question_len": 10,
                "question_blank": false,
                "timeout": 60.0,
            })
        ),
        Some(json!({"valid": false, "error": "choose two or three distinct runtimes"}))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-intake-discuss",
            &json!({
                "kind": "keep_reasons",
                "options": ["hqrun-1: keep   branch"],
                "runs": ["hqrun-1"],
            })
        ),
        Some(json!({"valid": true, "error": null, "reasons": {"hqrun-1": "keep branch"}}))
    );
    assert_eq!(
        SubRunPolicy::probe(
            "sub-run-intake-discuss",
            &json!({
                "kind": "keep_reasons",
                "options": ["subreq-1: nope"],
                "runs": ["subreq-1"],
            })
        ),
        Some(json!({
            "valid": false,
            "error": "--keep-checkout requires a unique RUN_ID:REASON for a sub run of this request",
            "reasons": {},
        }))
    );
}

#[test]
fn auto_start_rejects_provider_pins_and_preserves_readonly() {
    let mut input = json!({
        "runtime": "auto", "isolation": "worktree", "prompt_len": 12, "prompt_blank": false,
        "effort": null, "model": null, "requested_effect": "read", "approved_effect": null,
        "command": null
    });
    let check =
        |value: &serde_json::Value| SubRunPolicy::probe("sub-run-validate-start", value).unwrap();
    assert_eq!(check(&input)["isolation"], "readonly");
    input["task_kind"] = json!("explore");
    input["owner_override"] = json!(false);
    assert_eq!(check(&input)["valid"], true);
    input["model"] = json!("opus");
    assert_eq!(check(&input)["valid"], false);
    input["model"] = json!(null);
    input["owner_override"] = json!(true);
    assert_eq!(check(&input)["valid"], false);
    input["runtime"] = json!("claude");
    assert_eq!(check(&input)["valid"], true);
    input["task_kind"] = json!("unknown");
    assert_eq!(check(&input)["valid"], false);
}
