use super::GrokStatuslinePolicy;
use serde_json::json;

#[test]
fn render_policy_bridges_grok_renderer_limit_and_plan_segments() {
    let payload_text = r#"{"model":{"display_name":"Grok 4.7"},"workspace":{"current_dir":"/w/demo"},"context_window":{"used_percentage":16,"session_input_tokens":452844,"session_output_tokens":7925},"cost":{"total_cost_usd":0.364566},"trigger":"state"}"#;
    let plan_raw = r#"{"fetched_at":100,"data":{"week":{"percent":90}}}"#;
    let reply = GrokStatuslinePolicy::probe(
        "grok-statusline-render-policy",
        &json!({
            "payload_text": payload_text,
            "home": "/home/someone",
            "color": false,
            "usage_raw": "",
            "plan_raw": plan_raw,
            "now": 200.0,
            "limit_text": "limit hit 09:00",
        }),
    )
    .expect("valid grok render policy");
    assert_eq!(
        reply["base"],
        json!("Grok 4.7 · /w/demo · ctx 16% · $0.36 461k tok")
    );
    assert!(reply["plan"].as_str().unwrap().starts_with("!7d "));
    assert!(reply["line"]
        .as_str()
        .unwrap()
        .contains("461k tok · limit hit 09:00 · !7d "));
    assert_eq!(reply["write_stdout"], json!(true));
    assert_eq!(reply["trailing_newline"], json!(true));
    assert_eq!(reply["exit_code"], json!(0));
}

#[test]
fn render_policy_declines_refresh_interval_and_uses_usage_snapshot() {
    let refresh = GrokStatuslinePolicy::probe(
        "grok-statusline-render-policy",
        &json!({
            "payload_text": r#"{"trigger":"refresh_interval","model":"Grok"}"#,
            "home": "/home/someone",
            "color": false,
            "usage_raw": "",
            "plan_raw": null,
            "now": 100.0,
            "limit_text": "",
        }),
    );
    assert!(refresh.is_none());

    let fallback = GrokStatuslinePolicy::probe(
        "grok-statusline-render-policy",
        &json!({
            "payload_text": r#"{"transcript_path":"/s/updates.jsonl"}"#,
            "home": "/home/someone",
            "color": false,
            "usage_raw": r#"{"session":{"totalTokens":5000,"costUsdTicks":5000000000}}"#,
            "plan_raw": null,
            "now": 100.0,
            "limit_text": "",
        }),
    )
    .expect("usage snapshot renders");
    assert_eq!(fallback["line"], json!("$0.50 5k tok"));
}

#[test]
fn segment_policy_formats_context_session_and_trigger_output() {
    let warn = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({"mode": "context", "used": 80.0, "threshold": 0.0, "color": true}),
    )
    .expect("context warn");
    assert_eq!(
        warn,
        json!({"text": "\x1b[33mctx 80%\x1b[0m", "warn": true})
    );

    let wide = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({"mode": "context", "used": -0.5, "threshold": null, "color": false}),
    )
    .expect("ties even rounding");
    assert_eq!(wide, json!({"text": "ctx 0%", "warn": false}));

    let session = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({
            "mode": "session",
            "total": null,
            "tokens": 0.0,
            "ticks": 3645660000.0,
            "file_tokens": 460769.0,
        }),
    )
    .expect("session formatting");
    assert_eq!(session["text"], json!("$0.36 461k tok"));

    let tiny_cost = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({
            "mode": "session",
            "total": 0.004,
            "tokens": 1500.0,
            "ticks": null,
            "file_tokens": null,
        }),
    )
    .expect("tiny cost omitted");
    assert_eq!(tiny_cost["text"], json!("2k tok"));

    let millions = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({
            "mode": "session",
            "total": 0.005,
            "tokens": 1500000.0,
            "ticks": null,
            "file_tokens": null,
        }),
    )
    .expect("millions formatting");
    assert_eq!(millions["text"], json!("$0.01 1.5M tok"));

    let trigger = GrokStatuslinePolicy::probe(
        "grok-statusline-segment-policy",
        &json!({"mode": "trigger_output", "trigger": "refresh_interval", "line": ""}),
    )
    .expect("trigger_output");
    assert_eq!(
        trigger,
        json!({
            "refresh_cache": true,
            "write_stdout": false,
            "trailing_newline": true,
            "exit_code": 0,
        })
    );
}
