use super::ExperienceEvalPolicy;
use serde_json::json;

const SHA_A: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

#[test]
fn cli_parse_handles_defaults_prefixes_dash_values_help_and_errors() {
    let base = |argv: serde_json::Value, prescan: bool| {
        ExperienceEvalPolicy::probe(
            "experience-eval-cli-parse",
            &json!({
                "argv": argv,
                "default_engine_root": "/repo/scripts",
                "default_fixture": "/repo/tests/fixture.json",
                "prescan_ambiguity": prescan,
            }),
        )
        .expect("cli reply")
    };

    let def = base(json!([]), false);
    assert_eq!(def["action"], "run");
    assert_eq!(def["use_default_engine"], true);

    let custom = base(json!(["--f", "a.json", "--fix=-2", "--e=/hist"]), false);
    assert_eq!(custom["fixture"], "-2");
    assert_eq!(custom["engine_root"], "/hist");
    assert_eq!(custom["use_default_engine"], false);

    let dash = base(json!(["--fixture", "-.5"]), false);
    assert_eq!(dash["fixture"], "-.5");

    let help = base(json!(["--hel", "--", "--=x"]), true);
    assert_eq!(help["action"], "help");

    let ambig = base(json!(["--help", "--=x"]), true);
    assert_eq!(ambig["action"], "ambiguous_option");

    let no_prescan_help = base(json!(["--help", "--=x"]), false);
    assert_eq!(no_prescan_help["action"], "help");

    let missing = base(json!(["--fi"]), false);
    assert_eq!(missing["action"], "missing_value");
    assert_eq!(
        missing["error"],
        "argument --fixture: expected one argument"
    );

    let unrec = base(json!(["--unsupported"]), false);
    assert_eq!(unrec["action"], "unrecognized_option");
}

#[test]
fn validate_observation_prioritizes_duplicates_then_unknowns() {
    let ok = ExperienceEvalPolicy::probe(
        "experience-eval-validate-observation",
        &json!({"record_ids": ["a", "b"], "rendered_ids": ["a"]}),
    )
    .expect("ok");
    assert_eq!(ok["valid"], true);

    let dup = ExperienceEvalPolicy::probe(
        "experience-eval-validate-observation",
        &json!({"record_ids": ["a"], "rendered_ids": ["z", "z"]}),
    )
    .expect("dup");
    assert_eq!(dup["valid"], false);
    assert_eq!(dup["error"], "engine rendered duplicate ids");
    assert_eq!(dup["duplicate_ids"], json!(["z"]));

    let unknown = ExperienceEvalPolicy::probe(
        "experience-eval-validate-observation",
        &json!({"record_ids": ["a"], "rendered_ids": ["b"]}),
    )
    .expect("unknown");
    assert_eq!(unknown["valid"], false);
    assert_eq!(unknown["error"], "engine rendered an unknown fixture id");
    assert_eq!(unknown["unknown_ids"], json!(["b"]));
}

#[test]
fn validate_report_packet_checks_metrics_provenance_and_custom_order() {
    let metrics_ok = ExperienceEvalPolicy::probe(
        "experience-eval-validate-report-packet",
        &json!({
            "mode": "metrics_response",
            "expected_count": 1,
            "result": {
                "case_count": 1,
                "retrieval_case_count": 1,
                "total_payload_characters": 10,
                "metrics": {},
                "cases": [{"id": "c1"}],
            }
        }),
    )
    .expect("metrics");
    assert_eq!(metrics_ok["valid"], true);

    let prov_bad = ExperienceEvalPolicy::probe(
        "experience-eval-validate-report-packet",
        &json!({
            "mode": "input_provenance",
            "result": {
                "engine": {"path": "/abs/e.py", "sha256": SHA_A},
                "fixture": {"path": "rel/f.json", "sha256": SHA_A},
            }
        }),
    )
    .expect("prov");
    assert_eq!(prov_bad["valid"], false);
    assert_eq!(prov_bad["reason"], "invalid_entry");

    let report_text = json!({
        "synthetic": true,
        "evaluation_date": "2026-12-26",
        "case_count": 2,
        "cases": [{"id": "mixed"}, {"id": "목록"}],
        "inputs": {
            "engine": {"path": "/repo/scripts/agent_project_memory.py", "sha256": SHA_A},
            "fixture": {"path": "/tmp/custom.json", "sha256": SHA_A},
        }
    })
    .to_string();
    let pkt_ok = ExperienceEvalPolicy::probe(
        "experience-eval-validate-report-packet",
        &json!({
            "mode": "report_packet",
            "today": "2026-12-26",
            "observed_today": "2026-12-26",
            "expected_fixture_path": "/tmp/custom.json",
            "expected_engine_path": "/repo/scripts/agent_project_memory.py",
            "expected_ids": null,
            "custom_fixture": true,
            "result": {
                "text": report_text,
                "case_count": 2,
                "evaluation_date": "2026-12-26",
                "case_ids": ["mixed", "목록"],
            }
        }),
    )
    .expect("pkt");
    assert_eq!(pkt_ok["valid"], true);

    let pkt_bad_order = ExperienceEvalPolicy::probe(
        "experience-eval-validate-report-packet",
        &json!({
            "mode": "report_packet",
            "today": "2026-12-26",
            "observed_today": "2026-12-26",
            "expected_fixture_path": "/tmp/custom.json",
            "expected_engine_path": "/repo/scripts/agent_project_memory.py",
            "expected_ids": null,
            "custom_fixture": true,
            "result": {
                "text": report_text,
                "case_count": 2,
                "evaluation_date": "2026-12-26",
                "case_ids": ["목록", "mixed"],
            }
        }),
    )
    .expect("order");
    assert_eq!(pkt_bad_order["valid"], false);
    assert_eq!(pkt_bad_order["reason"], "case_order_mismatch");
}

#[test]
fn classify_report_covers_verdicts_limits_and_unknown_denominators() {
    let report = ExperienceEvalPolicy::probe(
        "experience-eval-classify-report",
        &json!({
            "case_count": 3,
            "retrieval_case_count": 2,
            "metrics": {"irrelevant_selections": 1, "misses": 0, "precision": 0.5, "recall": 1.0},
            "cases": [
                {"id": "c1", "category": "retrieval", "irrelevant_selections": 0, "misses": 0},
                {"id": "c2", "category": "known_lexical_limit", "irrelevant_selections": 1, "misses": 0,
                 "applicability_expectation": "explicit"},
                {"id": "c3", "category": "listing", "irrelevant_selections": 0, "misses": 0},
            ]
        }),
    )
    .expect("classify");
    assert_eq!(report["overall_status"], "degraded");
    assert_eq!(report["limitation_case_ids"], json!(["c2"]));
    assert_eq!(report["case_verdicts"][0]["verdict"], "exact_match");
    assert_eq!(report["case_verdicts"][1]["verdict"], "known_lexical_limit");
    assert_eq!(report["case_verdicts"][2]["verdict"], "listing_excluded");

    let unknown = ExperienceEvalPolicy::probe(
        "experience-eval-classify-report",
        &json!({
            "case_count": 1,
            "retrieval_case_count": 1,
            "metrics": {"irrelevant_selections": 0, "misses": 0, "precision": null, "recall": null},
            "cases": [{"id": "empty", "category": "retrieval", "irrelevant_selections": 0, "misses": 0}]
        }),
    )
    .expect("unknown");
    assert_eq!(unknown["overall_status"], "unknown_denominators");
}
