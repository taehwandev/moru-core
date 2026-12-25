use super::JudgeServicePolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_defaults_port_bounds_help_and_rejects_raw_token_flag() {
    let def = JudgeServicePolicy::probe("judge-service-cli-parse", &json!({"argv": []}))
        .expect("default");
    assert_eq!(def["action"], "run");
    assert_eq!(def["port"], 8765);
    assert_eq!(def["bind"], "127.0.0.1");

    let custom = JudgeServicePolicy::probe(
        "judge-service-cli-parse",
        &json!({"argv": ["--token-file", "/etc/tok", "--port", "0", "--keep-dir=/tmp/k", "--bind", "0.0.0.0"]}),
    )
    .expect("custom");
    assert_eq!(custom["token_file"], "/etc/tok");
    assert_eq!(custom["port"], 0);
    assert_eq!(custom["keep_dir"], "/tmp/k");

    let rejected_raw_token = JudgeServicePolicy::probe(
        "judge-service-cli-parse",
        &json!({"argv": ["--token", "secret"]}),
    )
    .expect("rejected");
    assert_eq!(rejected_raw_token["action"], "unrecognized_option");

    let bad_port = JudgeServicePolicy::probe(
        "judge-service-cli-parse",
        &json!({"argv": ["--port", "70000"]}),
    )
    .expect("bad port");
    assert_eq!(bad_port["action"], "invalid_port");
}

#[test]
fn request_guard_enforces_401_413_404_and_route_precedence() {
    let unauth = JudgeServicePolicy::probe(
        "judge-service-request-guard",
        &json!({"auth_matched": false, "content_length": 0, "path": "/unknown", "max_body_bytes": 100}),
    )
    .expect("unauth");
    assert_eq!(unauth["status"], 401);
    assert_eq!(unauth["error"], "unauthorized");

    let too_big = JudgeServicePolicy::probe(
        "judge-service-request-guard",
        &json!({"auth_matched": true, "content_length": 101, "path": "/unknown", "max_body_bytes": 100}),
    )
    .expect("413");
    assert_eq!(too_big["status"], 413);

    let unknown = JudgeServicePolicy::probe(
        "judge-service-request-guard",
        &json!({"auth_matched": true, "content_length": 50, "path": "/unknown", "max_body_bytes": 100}),
    )
    .expect("404");
    assert_eq!(unknown["status"], 404);

    let ok = JudgeServicePolicy::probe(
        "judge-service-request-guard",
        &json!({"auth_matched": true, "content_length": 50, "path": "/judge", "max_body_bytes": 100}),
    )
    .expect("200");
    assert_eq!(ok["allowed"], true);
    assert_eq!(ok["route"], "judge");
}

#[test]
fn state_and_response_policies_enforce_caps_truncation_and_basename_sanitization() {
    let long_key = "한".repeat(250);
    let capped = JudgeServicePolicy::probe(
        "judge-service-state-policy",
        &json!({
            "op": "put", "raw_key": long_key, "value_is_null": false,
            "value_is_dict": true, "key_exists": false, "state_len": 256, "max_keys": 256,
        }),
    )
    .expect("capped");
    assert_eq!(capped["key"].as_str().unwrap().chars().count(), 200);
    assert_eq!(capped["action"], "noop");

    let overwrite = JudgeServicePolicy::probe(
        "judge-service-state-policy",
        &json!({
            "op": "put", "raw_key": "k", "value_is_null": false,
            "value_is_dict": true, "key_exists": true, "state_len": 256, "max_keys": 256,
        }),
    )
    .expect("overwrite");
    assert_eq!(overwrite["action"], "set");

    let del = JudgeServicePolicy::probe(
        "judge-service-state-policy",
        &json!({
            "op": "put", "raw_key": "k", "value_is_null": true,
            "value_is_dict": false, "key_exists": true, "state_len": 1, "max_keys": 256,
        }),
    )
    .expect("del");
    assert_eq!(del["action"], "delete");

    let keep = JudgeServicePolicy::probe(
        "judge-service-response-policy",
        &json!({
            "mode": "keep_plan",
            "image_names": ["../../etc/passwd", "00-initial.jpg", ".."],
            "items_count": 1024,
            "results_count": 10,
        }),
    )
    .expect("keep");
    assert_eq!(keep["safe_images"], json!(["passwd", "00-initial.jpg"]));
    assert_eq!(keep["rejected_images"], json!([".."]));
    assert_eq!(keep["items_archive_eligible"], true);
    assert_eq!(keep["results_archive_eligible"], false);

    let err = JudgeServicePolicy::probe(
        "judge-service-response-policy",
        &json!({"mode": "error_response", "error_type": "ValueError", "error_message": "x".repeat(250)}),
    )
    .expect("err");
    assert_eq!(err["status"], 500);
    assert_eq!(
        err["body"]["error"].as_str().unwrap().len(),
        "ValueError: ".len() + 200
    );
}
