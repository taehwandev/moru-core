use super::FigmaHandoffPolicy;
use serde_json::json;

#[test]
fn cli_validate_args_enforces_bounds_and_token_presence_for_extract() {
    let dry = FigmaHandoffPolicy::probe(
        "figma-cli-validate-args",
        &json!({
            "scale": 2.0, "timeout": 60, "max_flow_depth": 4, "max_assets": null,
            "format": "png", "token_env": "FIGMA_TOKEN", "dry_run": true, "has_token": false,
        }),
    )
    .expect("dry");
    assert_eq!(dry["valid"], true);
    assert_eq!(dry["execution_mode"], "dry_run");

    let missing_tok = FigmaHandoffPolicy::probe(
        "figma-cli-validate-args",
        &json!({
            "scale": 2.0, "timeout": 60, "max_flow_depth": 4, "max_assets": 10,
            "format": "png", "token_env": "FIGMA_TOKEN", "dry_run": false, "has_token": false,
        }),
    )
    .expect("missing tok");
    assert_eq!(missing_tok["valid"], false);
    assert_eq!(
        missing_tok["error"],
        "Set FIGMA_TOKEN before running this command."
    );

    let bad_scale = FigmaHandoffPolicy::probe(
        "figma-cli-validate-args",
        &json!({
            "scale": 5.0, "timeout": 60, "max_flow_depth": 0, "max_assets": null,
            "format": "png", "token_env": "FIGMA_TOKEN", "dry_run": true, "has_token": false,
        }),
    )
    .expect("bad scale");
    assert_eq!(bad_scale["error"], "--scale must be between 0.01 and 4.0.");
}

#[test]
fn api_url_and_download_guards_block_ssrf_and_bad_headers() {
    let api_ok = FigmaHandoffPolicy::probe(
        "figma-api-url-guard",
        &json!({"mode": "api_origin", "url": "https://api.figma.com/v1/files/ABC"}),
    )
    .expect("api ok");
    assert_eq!(api_ok["allowed"], true);

    let api_bad = FigmaHandoffPolicy::probe(
        "figma-api-url-guard",
        &json!({"mode": "api_origin", "url": "https://attacker.example/v1/files/ABC"}),
    )
    .expect("api bad");
    assert_eq!(api_bad["allowed"], false);

    for (url, expected_err) in [
        (
            "http://cdn.example/a.svg",
            "Figma asset URL must be public HTTPS.",
        ),
        (
            "https://localhost/a.svg",
            "Figma asset URL must not target a local host.",
        ),
        (
            "https://169.254.169.254/a.svg",
            "Figma asset URL must not target a private address.",
        ),
        (
            "https://[::ffff:127.0.0.1]/a.svg",
            "Figma asset URL must not target a private address.",
        ),
    ] {
        let res = FigmaHandoffPolicy::probe(
            "figma-api-url-guard",
            &json!({"mode": "public_asset", "url": url}),
        )
        .expect("asset deny");
        assert_eq!(res["allowed"], false, "url={url}");
        assert_eq!(res["error"], expected_err, "url={url}");
    }

    let pub_domain = FigmaHandoffPolicy::probe(
        "figma-api-url-guard",
        &json!({"mode": "public_asset", "url": "https://cdn.example/a.svg"}),
    )
    .expect("pub domain");
    assert_eq!(pub_domain["allowed"], true);
    assert_eq!(pub_domain["needs_dns_check"], true);

    let dl_ok = FigmaHandoffPolicy::probe(
        "figma-api-download-guard",
        &json!({
            "expected_format": "jpeg", "content_length": "1024",
            "content_type": "image/jpeg; charset=binary", "max_download_bytes": 2048,
        }),
    )
    .expect("dl ok");
    assert_eq!(dl_ok["valid"], true);
    assert_eq!(dl_ok["normalized_format"], "jpg");

    let dl_bad_ct = FigmaHandoffPolicy::probe(
        "figma-api-download-guard",
        &json!({
            "expected_format": "png", "content_length": "10",
            "content_type": "text/html", "max_download_bytes": 2048,
        }),
    )
    .expect("dl bad ct");
    assert_eq!(dl_bad_ct["valid"], false);
}

#[test]
fn bundle_output_policy_blocks_path_escape_and_projects_report_lines() {
    let ok = FigmaHandoffPolicy::probe(
        "figma-bundle-output-policy",
        &json!({
            "mode": "portable_paths",
            "bundle_root": "/tmp/bundle",
            "entries": [["1:2", "/tmp/bundle/frames/1-2.png"]],
        }),
    )
    .expect("ok");
    assert_eq!(ok["valid"], true);
    assert_eq!(ok["paths"]["1:2"], "frames/1-2.png");

    let escape = FigmaHandoffPolicy::probe(
        "figma-bundle-output-policy",
        &json!({
            "mode": "portable_paths",
            "bundle_root": "/tmp/bundle",
            "entries": [["1:2", "/tmp/bundle2/evil.png"]],
        }),
    )
    .expect("escape");
    assert_eq!(escape["valid"], false);
    assert_eq!(
        escape["error"],
        "Generated file escaped the bundle root for node 1:2."
    );

    let report = FigmaHandoffPolicy::probe(
        "figma-bundle-output-policy",
        &json!({
            "mode": "report_lines",
            "root": "/tmp/bundle",
            "image_count": 2,
            "asset_count": 1,
            "warning_count": 3,
            "problem_count": 1,
        }),
    )
    .expect("report");
    assert_eq!(
        report["stderr_lines"],
        json!(["WARNING: design-summary.json failed 1 schema check(s)."])
    );
    assert_eq!(report["stdout_lines"].as_array().unwrap().len(), 6);
}
