use super::FigmaLiveSmokePolicy;
use serde_json::json;

#[test]
fn cli_plan_handles_skip_missing_url_and_extractor_command() {
    let skip = FigmaLiveSmokePolicy::probe(
        "figma-smoke-cli-plan",
        &json!({
            "url": null, "env_url": null, "scale": 3.0, "token_env": "FIGMA_TOKEN",
            "quick": false, "has_token": false,
            "python_executable": null, "tool_path": null, "tmp_dir": null,
        }),
    )
    .expect("skip");
    assert_eq!(skip["action"], "skip");
    assert_eq!(skip["exit_code"], 0);
    assert_eq!(
        skip["stdout_line"],
        "SKIP: FIGMA_TOKEN is not set — live smoke needs network + token."
    );

    let missing_url = FigmaLiveSmokePolicy::probe(
        "figma-smoke-cli-plan",
        &json!({
            "url": "", "env_url": null, "scale": 3.0, "token_env": "CUSTOM_TOK",
            "quick": false, "has_token": true,
            "python_executable": null, "tool_path": null, "tmp_dir": null,
        }),
    )
    .expect("missing url");
    assert_eq!(missing_url["action"], "error");
    assert_eq!(missing_url["exit_code"], 2);

    let run = FigmaLiveSmokePolicy::probe(
        "figma-smoke-cli-plan",
        &json!({
            "url": null, "env_url": "https://www.figma.com/design/ABC/Demo?node-id=1-2",
            "scale": 1.25, "token_env": "MOCK_TOKEN", "quick": false, "has_token": true,
            "python_executable": "/usr/bin/python3",
            "tool_path": "/repo/figma-handoff.py",
            "tmp_dir": "/tmp/figma-smoke-1",
        }),
    )
    .expect("run");
    assert_eq!(run["action"], "run");
    assert_eq!(
        run["command"],
        json!([
            "/usr/bin/python3",
            "/repo/figma-handoff.py",
            "--url",
            "https://www.figma.com/design/ABC/Demo?node-id=1-2",
            "--name",
            "smoke",
            "--out",
            "/tmp/figma-smoke-1",
            "--scale",
            "1.25",
            "--token-env",
            "MOCK_TOKEN",
            "--export-assets"
        ])
    );

    let quick_run = FigmaLiveSmokePolicy::probe(
        "figma-smoke-cli-plan",
        &json!({
            "url": "https://www.figma.com/design/ABC/Demo?node-id=1-2", "env_url": null,
            "scale": 3.0, "token_env": "FIGMA_TOKEN", "quick": true, "has_token": true,
            "python_executable": "/usr/bin/python3",
            "tool_path": "/repo/figma-handoff.py",
            "tmp_dir": "/tmp/figma-smoke-2",
        }),
    )
    .expect("quick run");
    let cmd = quick_run["command"].as_array().unwrap();
    assert!(!cmd.iter().any(|v| v == "--export-assets"));
    assert_eq!(cmd[9], "3.0");
}

#[test]
fn coverage_policy_classifies_layout_image_fill_and_svg_thresholds() {
    let failing = FigmaLiveSmokePolicy::probe(
        "figma-smoke-coverage-policy",
        &json!({
            "screens": 2, "layout_total": 0, "quick": false,
            "image_fill_total": 4, "image_fill_with_path": 3,
            "min_pct": 100, "svg_count": 0,
        }),
    )
    .expect("failing");
    assert_eq!(failing["ready"], false);
    assert_eq!(failing["image_fill_pct"], 75);
    assert_eq!(
        failing["all_failures"],
        json!([
            "no vector SVG assets exported (asset split broken?)",
            "layout coverage is empty for a non-empty handoff",
            "image-fill recovery 3/4 (75%) < 100%"
        ])
    );

    let quick_ok = FigmaLiveSmokePolicy::probe(
        "figma-smoke-coverage-policy",
        &json!({
            "screens": 1, "layout_total": 5, "quick": true,
            "image_fill_total": 4, "image_fill_with_path": 0,
            "min_pct": 100, "svg_count": 0,
        }),
    )
    .expect("quick ok");
    assert_eq!(quick_ok["ready"], true);
    assert_eq!(quick_ok["all_failures"], json!([]));

    let impossible = FigmaLiveSmokePolicy::probe(
        "figma-smoke-coverage-policy",
        &json!({
            "screens": 1, "layout_total": 1, "quick": false,
            "image_fill_total": 2, "image_fill_with_path": 3,
        }),
    );
    assert!(impossible.is_none());
}

#[test]
fn report_policy_projects_tails_finish_lines_summary_and_inspect_args() {
    let long_out = format!("  {}  ", "a".repeat(700));
    let long_err = format!("\n{}\n", "e".repeat(900));
    let tail = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({
            "mode": "extractor_tail",
            "stdout": long_out, "stderr": long_err, "returncode": 2,
        }),
    )
    .expect("tail");
    assert_eq!(tail["failed"], true);
    assert_eq!(tail["exit_code"], 1);
    assert_eq!(tail["stdout_tail"].as_str().unwrap().len(), 600);
    assert_eq!(tail["stderr_tail"].as_str().unwrap().len(), 800);
    assert_eq!(tail["status_line"], "FAIL: tool exited non-zero");

    let summary = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({
            "mode": "summary_line",
            "frame_count": 2, "sample": "(100, 200)", "svg_count": 3, "png_count": 1,
        }),
    )
    .expect("summary");
    assert_eq!(
        summary["line"],
        "frames=2 (for example: (100, 200)) assets: svg=3 png=1"
    );

    let pass = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({"mode": "finish_report", "failures": []}),
    )
    .expect("pass");
    assert_eq!(pass["exit_code"], 0);
    assert_eq!(pass["lines"], json!(["LIVE SMOKE PASS ✅"]));

    let fail = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({"mode": "finish_report", "failures": ["bad frame"]}),
    )
    .expect("fail");
    assert_eq!(fail["exit_code"], 1);
    assert_eq!(
        fail["lines"],
        json!(["LIVE SMOKE FAILURES:", " - bad frame"])
    );

    let ok_args = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({"mode": "inspect_existing_args", "args": ["/tmp/smoke", "1", "2.5"]}),
    )
    .expect("ok args");
    assert_eq!(ok_args["valid"], true);
    assert_eq!(ok_args["quick"], true);
    assert_eq!(ok_args["scale"], 2.5);

    let bad_args = FigmaLiveSmokePolicy::probe(
        "figma-smoke-report-policy",
        &json!({"mode": "inspect_existing_args", "args": ["relative/path", "1", "2.5"]}),
    )
    .expect("bad args");
    assert_eq!(bad_args["valid"], false);
    assert_eq!(bad_args["exit_code"], 2);
}
