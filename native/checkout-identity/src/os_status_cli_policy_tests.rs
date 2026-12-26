use super::*;
use serde_json::json;

#[test]
fn cli_dispatch_plan_enforces_mutual_exclusion_and_native_policy() {
    let conflict = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "cli_dispatch_plan",
            "long_runs": true, "efficiency_trends": true, "has_goal_usage": false,
            "work_type": "unknown", "validate": false, "all_projects": false, "month": "",
        }),
    )
    .unwrap();
    assert_eq!(conflict["valid"], false);

    let single_trend = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "cli_dispatch_plan",
            "long_runs": false, "efficiency_trends": true, "has_goal_usage": false,
            "work_type": "fix", "validate": false, "all_projects": false, "month": " 2026-10 ",
        }),
    )
    .unwrap();
    assert_eq!(
        single_trend,
        json!({
            "valid": true, "mode": "efficiency_trends", "allow_native_cli": false,
            "month_trimmed": "2026-10", "error": "",
        })
    );

    let all_trend = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "cli_dispatch_plan",
            "long_runs": false, "efficiency_trends": true, "has_goal_usage": false,
            "work_type": "fix", "validate": false, "all_projects": true, "month": "",
        }),
    )
    .unwrap();
    assert_eq!(all_trend["allow_native_cli"], true);
}

#[test]
fn long_runs_roots_and_table_render_match_python() {
    let roots = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "long_runs_roots_plan",
            "project": "/wt", "is_git_file": true,
            "common_dir_name": ".git", "common_parent": "/main",
        }),
    )
    .unwrap();
    assert_eq!(roots["roots"].as_array().unwrap().len(), 3);
    assert_eq!(roots["roots"][2], json!(["HQ", "/main/.moru/hq/runs", 300]));

    let empty = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({"kind": "long_runs_table_render", "rows": []}),
    )
    .unwrap();
    assert_eq!(empty, json!({"lines": ["기록된 긴 실행이 없습니다."]}));

    let table = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "long_runs_table_render",
            "rows": [["2026-01-01", "older"], ["2026-02-01", "newer"]],
        }),
    )
    .unwrap();
    assert_eq!(table["lines"][1], "newer");
    assert_eq!(table["lines"][2], "older");
}

#[test]
fn validate_envelope_and_adapter_contract_projection() {
    let env_fail = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({"kind": "validate_output_envelope", "failures": ["missing"], "has_snapshot": true}),
    )
    .unwrap();
    assert_eq!(env_fail, json!({"valid": false, "exit_code": 1}));

    let contract = OsStatusCliPolicy::probe(
        "os-status-cli-policy",
        &json!({
            "kind": "build_adapter_contract",
            "runtime": "codex",
            "capabilities": {"read_only": 1, "workspace_write": 0},
            "enforcement": "runtime-read-only",
        }),
    )
    .unwrap();
    assert_eq!(
        contract["contract"]["capabilities"],
        json!({"read_only": true, "workspace_write": false})
    );
}
