use super::FigmaValidatePolicy;
use serde_json::json;

#[test]
fn cli_policy_validates_argv_errors_receipts_and_report_envelope() {
    let bad_argv = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({"mode": "parse_args", "argv": ["figma_validate.py"]}),
    )
    .expect("bad argv");
    assert_eq!(bad_argv["valid"], false);
    assert_eq!(bad_argv["exit_code"], 2);
    assert_eq!(
        bad_argv["stderr"],
        "usage: python3 figma_validate.py <design-summary.json>\n"
    );

    let ok_argv = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({"mode": "parse_args", "argv": ["figma_validate.py", "/tmp/design-summary.json"]}),
    )
    .expect("ok argv");
    assert_eq!(ok_argv["valid"], true);
    assert_eq!(ok_argv["summary_path"], "/tmp/design-summary.json");

    let err = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({"mode": "read_error", "error": "boom"}),
    )
    .expect("read error");
    assert_eq!(err["exit_code"], 2);
    assert_eq!(err["stderr"], "ERROR: cannot read summary: boom\n");

    let good_cli = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({
            "mode": "cli_receipt_guard",
            "receipt": {"code": 1, "stdout": "out", "stderr": ""},
        }),
    )
    .expect("good cli");
    assert_eq!(good_cli["valid"], true);
    assert_eq!(good_cli["exit_code"], 1);

    let bad_cli = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({
            "mode": "cli_receipt_guard",
            "receipt": {"code": 3, "stdout": "out", "stderr": ""},
        }),
    )
    .expect("bad cli");
    assert_eq!(bad_cli["valid"], false);

    let good_loaded = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({
            "mode": "loaded_receipt_guard",
            "receipt": {"report": "# ok\n", "code": 0},
        }),
    )
    .expect("good loaded");
    assert_eq!(good_loaded["valid"], true);

    let bad_loaded = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({
            "mode": "loaded_receipt_guard",
            "receipt": {"report": "# ok\n", "code": 2},
        }),
    )
    .expect("bad loaded");
    assert_eq!(bad_loaded["valid"], false);

    let good_env = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({
            "mode": "report_envelope_guard",
            "rows": ["# Figma Handoff Validation Report\n\n## ✅ No Schema Violations\n\n## Fidelity Coverage\n- Screens: 0\n"],
        }),
    )
    .expect("good env");
    assert_eq!(good_env["valid"], true);

    let bad_env = FigmaValidatePolicy::probe(
        "figma-validate-cli-policy",
        &json!({"mode": "report_envelope_guard", "rows": ["truncated"]}),
    )
    .expect("bad env");
    assert_eq!(bad_env["valid"], false);
}

#[test]
fn classify_problems_buckets_root_metadata_visibility_layout_and_assets() {
    let clean =
        FigmaValidatePolicy::probe("figma-validate-classify-problems", &json!({"problems": []}))
            .expect("clean");
    assert_eq!(clean["valid"], true);
    assert_eq!(clean["exit_code"], 0);
    assert_eq!(clean["section_header"], "## ✅ No Schema Violations");

    let mixed = FigmaValidatePolicy::probe(
        "figma-validate-classify-problems",
        &json!({
            "problems": [
                "missing top-level key: screens",
                "meta.fileKey missing",
                "implementationInventory rendered and excluded node ids overlap: 1:2",
                "assetCandidates includes excluded node id: 1:2",
                "layoutNodes[0].strokeWeight invalid: -1",
                "components[0].componentId missing",
                "custom unexpected diagnostic"
            ]
        }),
    )
    .expect("mixed");
    assert_eq!(mixed["valid"], false);
    assert_eq!(mixed["exit_code"], 1);
    assert_eq!(mixed["problem_count"], 7);
    assert_eq!(mixed["has_visibility_violation"], true);
    assert_eq!(mixed["section_header"], "## ❌ Schema Violations (7)");
    assert_eq!(mixed["counts"]["root"], 1);
    assert_eq!(mixed["counts"]["metadata"], 1);
    assert_eq!(mixed["counts"]["visibility"], 2);
    assert_eq!(mixed["counts"]["layout"], 1);
    assert_eq!(mixed["counts"]["components_assets"], 1);
    assert_eq!(mixed["counts"]["other"], 1);
}

#[test]
fn coverage_metrics_projects_percentages_and_anomalies() {
    let empty = FigmaValidatePolicy::probe(
        "figma-validate-coverage-metrics",
        &json!({
            "screens": 1, "layout_total": 0,
            "image_fill_with_path": 0, "image_fill_total": 0,
            "assets_with_path": 0, "assets_total": 0,
            "variables_metadata_available": false, "warnings_other": -1,
        }),
    )
    .expect("empty");
    assert_eq!(empty["image_percent"], 100);
    assert_eq!(empty["asset_percent"], 0);
    assert_eq!(empty["variables_status"], "unavailable");
    assert_eq!(empty["has_overlapping_warnings"], true);
    assert_eq!(empty["has_empty_layout_for_screens"], true);

    let partial = FigmaValidatePolicy::probe(
        "figma-validate-coverage-metrics",
        &json!({
            "screens": 2, "layout_total": 10,
            "image_fill_with_path": 3, "image_fill_total": 4,
            "assets_with_path": 5, "assets_total": 8,
            "variables_metadata_available": true, "warnings_other": 2,
        }),
    )
    .expect("partial");
    assert_eq!(partial["image_percent"], 75);
    assert_eq!(partial["asset_percent"], 62);
    assert_eq!(partial["variables_status"], "available");
    assert_eq!(partial["has_overlapping_warnings"], false);
    assert_eq!(partial["has_empty_layout_for_screens"], false);
}
