use super::GrokStatuslineSetupPolicy;
use serde_json::json;

#[test]
fn setup_plan_appends_updates_in_place_and_honors_conflict_and_dry_run() {
    let conflict = GrokStatuslineSetupPolicy::probe(
        "grok-statusline-setup-plan",
        &json!({
            "original": "[compat]\nclaude.hooks = true\n",
            "table": "compat.claude",
            "entries": [["hooks", "false"]],
            "dry_run": false,
            "has_conflict": true,
        }),
    )
    .expect("conflict");
    assert_eq!(
        conflict,
        json!({"status": "conflict", "should_write": false, "updated_text": null})
    );

    let missing = GrokStatuslineSetupPolicy::probe(
        "grok-statusline-setup-plan",
        &json!({
            "original": "[cli]\nx = 1\n",
            "table": "ui.status_line",
            "entries": [
                ["type", "\"command\""],
                ["command", "\"'moru' grok-statusline\""],
                ["refresh_interval", "300"],
            ],
            "dry_run": true,
            "has_conflict": false,
        }),
    )
    .expect("dry_run missing");
    assert_eq!(
        missing,
        json!({"status": "missing", "should_write": false, "updated_text": null})
    );

    let installed = GrokStatuslineSetupPolicy::probe(
        "grok-statusline-setup-plan",
        &json!({
            "original": "[compat.claude]\nhooks = true\nskills = true\n\n[cli]\nx = 1\n",
            "table": "compat.claude",
            "entries": [["hooks", "false"]],
            "dry_run": false,
            "has_conflict": false,
        }),
    )
    .expect("in-place update");
    assert_eq!(installed["status"], json!("installed"));
    assert_eq!(installed["should_write"], json!(true));
    assert_eq!(
        installed["updated_text"],
        json!("[compat.claude]\nhooks = false\nskills = true\n\n[cli]\nx = 1\n")
    );

    let ok = GrokStatuslineSetupPolicy::probe(
        "grok-statusline-setup-plan",
        &json!({
            "original": "[compat . claude] # comment\nhooks = false\n",
            "table": "compat.claude",
            "entries": [["hooks", "false"]],
            "dry_run": false,
            "has_conflict": false,
        }),
    )
    .expect("idempotent ok");
    assert_eq!(
        ok,
        json!({"status": "ok", "should_write": false, "updated_text": null})
    );
}
