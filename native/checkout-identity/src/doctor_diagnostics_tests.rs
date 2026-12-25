use super::*;

fn empty_markers() -> Value {
    json!({
        "swift": false,
        "gradle": false,
        "rust": false,
        "go": false,
        "python_packaged": false,
        "python_scripts": false,
    })
}

#[test]
fn expand_permissions_matches_all_stacks_and_order() {
    let result = DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({
            "markers": {
                "swift": true,
                "gradle": true,
                "rust": true,
                "go": true,
                "python_packaged": true,
                "python_scripts": true,
            },
            "node_scripts": [["lint"], ["lint", "한글"]],
        }),
    )
    .unwrap();
    let entries: Vec<&str> = result["entries"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item.as_str().unwrap())
        .collect();
    assert_eq!(result["count"].as_u64(), Some(entries.len() as u64));
    assert_eq!(entries.first(), Some(&"Bash(swift build)"));
    assert_eq!(entries.last(), Some(&"Bash(pip3 install *)"));
    assert!(entries.contains(&"Bash(npm run lint)"));
    assert!(entries.contains(&"Bash(yarn 한글 *)"));
    assert!(entries.contains(&"Bash(yarn install)"));
    assert!(entries.contains(&"Edit(**/*.py)"));
    // 8 swift + (16 scripts + 18 install) node + 4 gradle + 10 rust + 14 go + 15 python = 85
    assert_eq!(entries.len(), 85);
}

#[test]
fn expand_permissions_preserves_node_wildcard_dedupe_and_empty_manifest() {
    let empty_manifest = DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": empty_markers(), "node_scripts": [[]]}),
    )
    .unwrap();
    assert_eq!(empty_manifest["count"].as_u64(), Some(18));

    let overlap = DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": empty_markers(), "node_scripts": [["install", "install *", "*", "x", "x *"]]}),
    )
    .unwrap();
    let entries = overlap["entries"].as_array().unwrap();
    // 5 names, 2 wildcard overlaps ("install *", "x *") -> 4 * (10 - 2) = 32;
    // yarn install overlap: "*", "install", "install"|"install *" = 3 -> 32 + 18 - 3 = 47
    assert_eq!(entries.len(), 47);
    assert_eq!(overlap["count"].as_u64(), Some(47));
}

#[test]
fn expand_permissions_declines_invalid_shapes_and_bounds() {
    assert!(DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": empty_markers(), "node_scripts": [], "extra": 1}),
    )
    .is_none());
    assert!(DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": {"swift": 1, "gradle": false, "rust": false, "go": false, "python_packaged": false, "python_scripts": false}, "node_scripts": []}),
    )
    .is_none());
    assert!(DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": empty_markers(), "node_scripts": [[1]]}),
    )
    .is_none());
    let huge = "a".repeat(MAX_SCRIPT_BYTES + 1);
    assert!(DoctorDiagnostics::probe(
        "doctor-permission-expand",
        &json!({"markers": empty_markers(), "node_scripts": [[huge]]}),
    )
    .is_none());
}

#[test]
fn parse_cli_args_handles_defaults_equals_overrides_and_declines() {
    let default =
        DoctorDiagnostics::probe("doctor-cli-args", &json!({"argv": [], "cwd": "/repo/app"}))
            .unwrap();
    assert_eq!(
        default,
        json!({"project": "/repo/app", "format": "markdown"})
    );

    let parsed = DoctorDiagnostics::probe(
        "doctor-cli-args",
        &json!({
            "argv": ["--project", "/first", "--format=json", "--project=/second 한글", "--format", "markdown"],
            "cwd": "/repo/app",
        }),
    )
    .unwrap();
    assert_eq!(
        parsed,
        json!({"project": "/second 한글", "format": "markdown"})
    );

    for bad_argv in [
        json!(["--help"]),
        json!(["-h"]),
        json!(["--format", "yaml"]),
        json!(["--format=xml"]),
        json!(["--project"]),
        json!(["--project", "-dash"]),
        json!(["--proj", "/x"]),
        json!(["positional"]),
        json!(["--"]),
    ] {
        assert!(DoctorDiagnostics::probe(
            "doctor-cli-args",
            &json!({"argv": bad_argv, "cwd": "/repo/app"}),
        )
        .is_none());
    }
}

#[test]
fn classify_health_orders_stacks_recommendations_and_reasons() {
    let healthy = DoctorDiagnostics::probe(
        "doctor-health-classify",
        &json!({
            "stack_markers": {
                "swift": false,
                "node": true,
                "gradle": false,
                "rust": true,
                "go": false,
                "python": true,
            },
            "agents_md_present": true,
            "managed_routing_block": true,
            "launcher_issue": "",
            "moru_launcher": "/home/u/.moru/bin/moru-hook",
            "project": "/repo/demo",
            "routing_template": "/rules/templates/repo-agents-routing.md",
            "expired_or_due": 0,
        }),
    )
    .unwrap();
    assert_eq!(healthy["stacks"], json!(["node", "rust", "python"]));
    assert_eq!(healthy["status"], json!("ok"));
    assert_eq!(healthy["recommendations"], json!([]));
    assert_eq!(healthy["attention_reasons"], json!([]));
    assert_eq!(healthy["needs_routing_block"], json!(false));
    assert_eq!(healthy["healthy"], json!(true));

    let attention = DoctorDiagnostics::probe(
        "doctor-health-classify",
        &json!({
            "stack_markers": {
                "swift": true,
                "node": false,
                "gradle": false,
                "rust": false,
                "go": false,
                "python": false,
            },
            "agents_md_present": false,
            "managed_routing_block": false,
            "launcher_issue": "Moru Core stable launcher is missing or stale.",
            "moru_launcher": "/home/u/.moru/bin/moru-hook",
            "project": "/repo/demo",
            "routing_template": "/rules/templates/repo-agents-routing.md",
            "expired_or_due": 2,
        }),
    )
    .unwrap();
    assert_eq!(attention["status"], json!("attention"));
    assert_eq!(attention["healthy"], json!(false));
    assert_eq!(attention["needs_routing_block"], json!(true));
    assert_eq!(
        attention["attention_reasons"],
        json!(["launcher_issue", "missing_agents_md", "project_memory_due"])
    );
    assert_eq!(attention["recommendations"].as_array().unwrap().len(), 3);
}
