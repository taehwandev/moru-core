use super::*;

#[test]
fn porcelain_paths_resolves_renames_dedupes_and_filters_moru_state() {
    let res = NextActionPolicy::probe(
        "next-action-porcelain-paths",
        &json!({"output": "?? tests/test_b.py\nR  old.py -> \"scripts/a b.py\"\n?? .moru/runs/x\n M tests/test_b.py\n"}),
    )
    .unwrap();
    assert_eq!(res["paths"], json!(["scripts/a b.py", "tests/test_b.py"]));
}

#[test]
fn step_decision_covers_verify_pre_review_review_closeout_and_finish() {
    let verify = NextActionPolicy::probe(
        "next-action-step-decision",
        &json!({
            "remaining": ["tests", "review hook", "retrospective check"],
            "verify_cmd": "moru-hook verify --test-selector test_a",
            "launcher": "moru-hook",
            "project": "/tmp/my repo",
            "evidence": "/tmp/my repo/.moru/runs/r/preflight.json",
            "review_flags": ["--code-review-evidence", "--docs-freshness-evidence"],
        }),
    )
    .unwrap();
    assert_eq!(verify["next_step"], json!("verify"));
    assert_eq!(
        verify["copyable_command"],
        json!("moru-hook verify --test-selector test_a")
    );

    let review = NextActionPolicy::probe(
        "next-action-step-decision",
        &json!({
            "remaining": ["review hook", "retrospective check"],
            "verify_cmd": null,
            "launcher": "moru-hook",
            "project": "/tmp/my repo",
            "evidence": "/tmp/my repo/p.json",
            "review_flags": ["--code-review-evidence"],
        }),
    )
    .unwrap();
    assert_eq!(review["next_step"], json!("review"));
    assert!(review["copyable_command"]
        .as_str()
        .unwrap()
        .contains("review --project '/tmp/my repo'"));

    let closeout = NextActionPolicy::probe(
        "next-action-step-decision",
        &json!({
            "remaining": ["retrospective check"],
            "verify_cmd": null,
            "launcher": "moru-hook",
            "project": "/tmp/repo",
            "evidence": "/tmp/repo/p.json",
            "review_flags": [],
        }),
    )
    .unwrap();
    assert_eq!(closeout["next_step"], json!("record_closeout_gates"));
    assert_eq!(closeout["target_gates"], json!(["retrospective check"]));
    assert!(closeout["copyable_command"].is_null());

    let done = NextActionPolicy::probe(
        "next-action-step-decision",
        &json!({
            "remaining": [],
            "verify_cmd": null,
            "launcher": "moru-hook",
            "project": "/tmp/repo",
            "evidence": "/tmp/repo/p.json",
            "review_flags": [],
        }),
    )
    .unwrap();
    assert_eq!(done["next_step"], json!("finish"));
}

#[test]
fn no_active_and_render_markdown_match_exact_text_format() {
    let no_active = NextActionPolicy::probe(
        "next-action-no-active",
        &json!({"launcher": "local hook", "project": "/tmp/a'b", "rules_root": "/rules"}),
    )
    .unwrap();
    assert_eq!(no_active["next_step"], json!("start"));
    assert!(no_active["copyable_command"]
        .as_str()
        .unwrap()
        .starts_with("'local hook' start --project '/tmp/a'\"'\"'b' --rules /rules"));

    let rendered = NextActionPolicy::probe(
        "next-action-render-markdown",
        &json!({
            "status": "active_run",
            "project": "/tmp/repo",
            "run_id": "abcd",
            "command": "refactor",
            "evidence": "/tmp/repo/p.json",
            "remaining_gates": ["tests", "review hook"],
            "next_step": "verify",
            "copyable_command": "moru-hook verify",
            "extra_template_lines": ["Bounded verification batch: 1 remaining"],
            "suggested_commands": ["python3 -m py_compile a.py"],
            "remaining_test_selectors": ["test_x", "test_y"],
            "omissions": [{"kind": "skipped", "target": "a.txt", "reason": "non-code"}],
            "coverage_note": "Targeted checks only.",
        }),
    )
    .unwrap();
    let text = rendered["text"].as_str().unwrap();
    assert!(text.contains("- remaining gates: ['tests', 'review hook']"));
    assert!(
        text.contains("- remaining test selectors beyond 64-selector batch (2): test_x, test_y")
    );
    assert!(text.contains("  * [skipped] a.txt: non-code"));
    assert!(text.contains("- verification scope note: Targeted checks only."));
}
