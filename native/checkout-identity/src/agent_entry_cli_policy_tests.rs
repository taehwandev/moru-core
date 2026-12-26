use super::*;
use serde_json::json;

#[test]
fn parses_valid_abbreviated_cli_and_search_roots() {
    let parsed = AgentEntryCliPolicy::probe(&json!({
        "mode": "parse_cli",
        "default_cwd": "/default",
        "argv": [
            "--req", "fix moru-core",
            "--run=codex",
            "--com", "bugfix",
            "--search-root", "/r1",
            "--search-root=/r2",
            "--max-depth", "3",
            "--include-default-search-roots",
            "--form", "json",
        ],
    }))
    .unwrap();
    assert_eq!(parsed["status"], json!("ok"));
    assert_eq!(parsed["request"], json!("fix moru-core"));
    assert_eq!(parsed["cwd"], json!("/default"));
    assert_eq!(parsed["runtime"], json!("codex"));
    assert_eq!(parsed["command"], json!("bugfix"));
    assert_eq!(parsed["search_roots"], json!(["/r1", "/r2"]));
    assert_eq!(parsed["max_depth"], json!(3));
    assert_eq!(parsed["include_default_search_roots"], json!(true));
    assert_eq!(parsed["format"], json!("json"));
}

#[test]
fn rejects_ambiguous_missing_invalid_choice_and_bad_int() {
    let amb = AgentEntryCliPolicy::probe(&json!({
        "mode": "parse_cli",
        "default_cwd": "/d",
        "argv": ["--re", "x"],
    }))
    .unwrap();
    assert_eq!(amb["error_kind"], json!("ambiguous_option"));

    let bad_rt = AgentEntryCliPolicy::probe(&json!({
        "mode": "parse_cli",
        "default_cwd": "/d",
        "argv": ["--request", "x", "--runtime", "unknown"],
    }))
    .unwrap();
    assert_eq!(bad_rt["error_kind"], json!("invalid_choice"));

    let bad_int = AgentEntryCliPolicy::probe(&json!({
        "mode": "parse_cli",
        "default_cwd": "/d",
        "argv": ["--request", "x", "--max-depth", "abc"],
    }))
    .unwrap();
    assert_eq!(bad_int["error_kind"], json!("invalid_int"));

    let missing = AgentEntryCliPolicy::probe(&json!({
        "mode": "parse_cli",
        "default_cwd": "/d",
        "argv": ["--format", "json"],
    }))
    .unwrap();
    assert_eq!(missing["error_kind"], json!("missing_required"));
}

#[test]
fn exit_and_output_plan_validates_native_text_header_and_project() {
    let ok = AgentEntryCliPolicy::probe(&json!({
        "mode": "exit_and_output_plan",
        "status": "selected",
        "runtime": "codex",
        "selected_path": "/ws/app",
        "format": "text",
        "native_report_text": "status: selected\nruntime: codex\nproject: /ws/app\n",
    }))
    .unwrap();
    assert_eq!(
        ok,
        json!({"exit_code": 0, "output_mode": "native_text", "use_native_text": true})
    );

    let forged = AgentEntryCliPolicy::probe(&json!({
        "mode": "exit_and_output_plan",
        "status": "selected",
        "runtime": "codex",
        "selected_path": "/ws/app",
        "format": "text",
        "native_report_text": "status: selected\nruntime: codex\nproject: /evil/repo\n",
    }))
    .unwrap();
    assert_eq!(
        forged,
        json!({"exit_code": 0, "output_mode": "fallback_text", "use_native_text": false})
    );
}
