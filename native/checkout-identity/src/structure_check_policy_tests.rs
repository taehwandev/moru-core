use super::StructureCheckPolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_options_prefixes_help_and_errors() {
    let ok = StructureCheckPolicy::probe(
        "structure-check-cli-parse",
        &json!({"argv": ["--p", "/tmp/repo", "--review-path", "src/a.py", "--r=src/b.py"]}),
    )
    .expect("valid cli parse");
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/repo");
    assert_eq!(ok["review_paths"], json!(["src/a.py", "src/b.py"]));
    assert_eq!(ok["exit_code"], 0);

    let dd_only =
        StructureCheckPolicy::probe("structure-check-cli-parse", &json!({"argv": ["--"]}))
            .expect("bare separator");
    assert_eq!(dd_only["status"], "ok");
    assert_eq!(dd_only["project"], json!(null));

    let dd_extra = StructureCheckPolicy::probe(
        "structure-check-cli-parse",
        &json!({"argv": ["--", "--project"]}),
    )
    .expect("post separator arg");
    assert_eq!(dd_extra["status"], "error");
    assert_eq!(dd_extra["error_kind"], "unrecognized_arguments");
    assert_eq!(dd_extra["error_detail"], "--project");

    let help = StructureCheckPolicy::probe(
        "structure-check-cli-parse",
        &json!({"argv": ["--project", "/tmp/repo", "-h"]}),
    )
    .expect("help flag");
    assert_eq!(help["status"], "help");
    assert_eq!(help["exit_code"], 0);

    let bad_help =
        StructureCheckPolicy::probe("structure-check-cli-parse", &json!({"argv": ["--help=1"]}))
            .expect("help with inline arg");
    assert_eq!(bad_help["status"], "error");
    assert_eq!(bad_help["error_kind"], "ignored_argument");

    let missing_arg = StructureCheckPolicy::probe(
        "structure-check-cli-parse",
        &json!({"argv": ["--project", "--review-path", "a.py"]}),
    )
    .expect("missing project arg");
    assert_eq!(missing_arg["status"], "error");
    assert_eq!(missing_arg["error_kind"], "expected_argument");
    assert_eq!(missing_arg["error_detail"], "--project");
}

#[test]
fn config_guard_detects_base_drift_moru_and_env_overrides() {
    let reply = StructureCheckPolicy::probe(
        "structure-config-guard",
        &json!({
            "is_git_repo": true,
            "default_rule_path": ".agents/structure-rules.json",
            "base_label": "main",
            "base_text": null,
            "target_text": "{\"limits\":{}}",
            "base_payload": null,
            "moru_payload": {"limits": {"max_added_lines": 500}},
            "override_payload": {"exclude_paths": ["assets/**"]}
        }),
    )
    .expect("guard reply");
    assert!(reply["drift_failure"]
        .as_str()
        .unwrap()
        .contains("changed relative to base (main)"));
    let overrides = reply["override_failures"].as_array().unwrap();
    assert_eq!(overrides.len(), 2);
    assert!(overrides[0]
        .as_str()
        .unwrap()
        .contains(".moru/structure-rules.json"));
    assert!(overrides[1]
        .as_str()
        .unwrap()
        .contains("MORU_STRUCTURE_RULES"));

    let matching = StructureCheckPolicy::probe(
        "structure-config-guard",
        &json!({
            "is_git_repo": true,
            "default_rule_path": ".agents/structure-rules.json",
            "base_label": "HEAD",
            "base_text": "{\"limits\":{\"max_added_lines\":400}}",
            "target_text": "{\"limits\":{\"max_added_lines\":400}}",
            "base_payload": {"limits": {"max_added_lines": 400}},
            "moru_payload": {"rules": []},
            "override_payload": {"limits": {"max_added_lines": 400}}
        }),
    )
    .expect("matching reply");
    assert_eq!(matching["drift_failure"], json!(null));
    assert_eq!(matching["override_failures"], json!([]));
}

#[test]
fn limits_validate_enforces_aliases_types_caps_and_blender_flag() {
    let reply = StructureCheckPolicy::probe(
        "structure-limits-validate",
        &json!({
            "path_label": ".agents/structure-rules.json",
            "raw_limits": {
                "max_file_lines": 600,
                "max_source_file_lines": 700,
                "max_block_lines": 180,
                "max_added_lines": 900,
                "max_changed_paths": true,
                "max_public_owners": 0,
                "bogus_key": 10
            },
            "include_blender_flag": true,
            "raw_exclude_blender_scripts": "yes"
        }),
    )
    .expect("limits reply");
    assert_eq!(
        reply["limits"],
        json!({"max_source_file_lines": 600, "max_function_lines": 180})
    );
    assert_eq!(reply["exclude_blender_scripts"], false);
    assert!(reply["blender_failure"]
        .as_str()
        .unwrap()
        .contains("must be a boolean"));
    let failures = reply["failures"].as_array().unwrap();
    assert_eq!(failures.len(), 4);
    assert!(failures[0]
        .as_str()
        .unwrap()
        .contains("exceeds maximum allowed cap (600)"));
    assert!(failures[1]
        .as_str()
        .unwrap()
        .contains("must be a positive integer"));
    assert!(failures[2]
        .as_str()
        .unwrap()
        .contains("must be a positive integer"));
    assert!(failures[3]
        .as_str()
        .unwrap()
        .contains("unknown limits key `bogus_key`"));
}

#[test]
fn glob_policy_rejects_catchall_code_extensions_and_broad_roots() {
    let batch = StructureCheckPolicy::probe(
        "structure-glob-policy",
        &json!({
            "mode": "batch",
            "path_label": ".agents/structure-rules.json",
            "raw_exclude_paths": ["assets/**", "assets/**", "**", "**/*.py", "src/**", "generated/*.ts"],
            "raw_creative_paths": ["src/scenes/**", "**", "**/*.js", "SRC/**", "lib/**/*.py", "src/scenes/**"]
        }),
    )
    .expect("glob batch");
    assert_eq!(batch["exclude_paths"], json!(["assets/**"]));
    assert_eq!(batch["creative_paths"], json!(["src/scenes/**"]));
    let failures = batch["failures"].as_array().unwrap();
    assert_eq!(failures.len(), 8);
    assert!(failures[0]
        .as_str()
        .unwrap()
        .contains("catch-all pattern `**`"));
    assert!(failures[1]
        .as_str()
        .unwrap()
        .contains("code extension `.py`"));
    assert!(failures[2]
        .as_str()
        .unwrap()
        .contains("broad code root `src` catch-all"));
    assert!(failures[3]
        .as_str()
        .unwrap()
        .contains("code extension `.ts`"));
    assert!(failures[4]
        .as_str()
        .unwrap()
        .contains("catch-all pattern `**`"));
    assert!(failures[5]
        .as_str()
        .unwrap()
        .contains("repo-wide code extension match `.js`"));
    assert!(failures[6]
        .as_str()
        .unwrap()
        .contains("broad code root `SRC` catch-all"));
    assert!(failures[7]
        .as_str()
        .unwrap()
        .contains("broad code root `lib` match"));

    let bad_list = StructureCheckPolicy::probe(
        "structure-glob-policy",
        &json!({
            "mode": "string_list",
            "path_label": "rules.json",
            "field": "paths",
            "value": ["ok", "   "]
        }),
    )
    .expect("string_list");
    assert_eq!(bad_list["items"], json!([]));
    assert!(bad_list["failure"]
        .as_str()
        .unwrap()
        .contains("must be a list of strings"));
}
