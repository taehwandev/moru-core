//! owner: synthetic experience parity; allowed imports: memory evaluators, std, JSON;
//! forbidden imports: real stores, writes, providers; callers/tests: MemoryProcess tests;
//! verification: independent Python expectations from test_agent_experience_eval.py.
use super::{
    experience::ExperienceMetrics, experience_cli::ExperienceCli,
    experience_fixture::ExperienceFixture, experience_records::ExperienceRecords,
};
use crate::memory_terms::MemoryTerms;
use serde_json::{json, Value};
use std::path::Path;

const A: &str = "0000000000000001";
const B: &str = "0000000000000002";
const C: &str = "0000000000000003";

#[test]
fn observation_counts_unicode_scalars_and_rejects_non_text_payloads() {
    let mut input =
        json!({"observations":[[batch()["cases"][0], [A,B], [A,B], ["한😀", "e\u{301}"]]]});
    let report = ExperienceMetrics::evaluate(&input).unwrap();
    assert_eq!(report["total_payload_characters"], 4);
    assert_eq!(report["cases"][0]["payload_characters"], 4);
    assert_eq!(report["metrics"]["payload_characters"], 4);
    assert_eq!(report["metrics"]["misses"], 0);
    input["observations"][0][3][1] = Value::Null;
    assert!(ExperienceMetrics::evaluate(&input).is_none());
}

fn batch() -> Value {
    json!({
        "unicode": MemoryTerms::version(), "today": "2024-02-29",
        "limits": {"items": 3, "chars": 1200, "previous": 160},
        "records": [
            {"id": A, "body": "First.", "source": "synthetic fixture"},
            {"id": B, "body": "Second.", "source": "synthetic fixture"},
            {"id": C, "body": "Third.", "source": "synthetic fixture"}
        ],
        "cases": [{"id": "mixed", "category": "arithmetic", "request": "first",
                   "expected_relevant": [A, B]}]
    })
}

#[test]
fn scores_rendered_ids_instead_of_all_ranked_candidates() {
    let result = ExperienceMetrics::evaluate(&json!({"observations": [
        [batch()["cases"][0], [A, B, C], [A, C], ["one", "three"]]
    ]}))
    .unwrap();
    assert_eq!(result["metrics"]["precision"], 0.5);
    assert_eq!(result["metrics"]["recall"], 0.5);
    assert_eq!(result["cases"][0]["missed_ids"], json!([B]));
    assert_eq!(result["cases"][0]["false_inclusions"], json!([C]));
}

#[test]
fn empty_denominators_leave_scores_unknown() {
    let mut request = batch();
    request["cases"][0]["request"] = json!("unrelated");
    request["cases"][0]["expected_relevant"] = json!([]);
    let result = ExperienceCli::evaluate(request).unwrap();
    assert_eq!(result["metrics"].get("precision"), Some(&Value::Null));
    assert_eq!(result["metrics"].get("recall"), Some(&Value::Null));
}

#[test]
fn listing_contributes_payload_without_inflating_retrieval() {
    let mut request = batch();
    request["limits"]["items"] = json!(1);
    request["cases"].as_array_mut().unwrap().push(json!({
        "id": "all", "category": "listing", "expected_relevant": [A]
    }));
    let result = ExperienceCli::evaluate(request).unwrap();
    assert_eq!(result["case_count"], 2);
    assert_eq!(result["retrieval_case_count"], 1);
    assert_eq!(result["metrics"]["recall"], 0.5);
    assert_eq!(result["metrics"]["payload_characters"], 102);
    assert_eq!(result["total_payload_characters"], 204);
}

#[test]
fn preparation_materializes_expiry_without_mutating_conditions() {
    let input = json!({"today": "2024-02-29", "records": [{
        "id": A, "body": "First.", "source": "synthetic fixture",
        "applies_when": "A qualifying symptom.", "review_in_days": 0
    }]});
    let prepared = ExperienceRecords::evaluate(&input).unwrap();
    let row = &prepared["records"][0];
    assert_eq!(row["applies_when"], "A qualifying symptom.");
    assert_eq!(row["review_on"], "2024-02-29");
    assert!(row.get("review_in_days").is_none());
    assert_eq!(input["records"][0]["review_in_days"], 0);
}

#[test]
fn calendar_rollovers_preserve_canonical_digest_and_decline_overflow() {
    let mut input = json!({"today": "2000-02-28", "records": [{
        "id": A, "review_in_days": 1, "body": "한글 \"quote\" \\ 🚀 é",
        "source": "synthetic fixture", "scope": "all", "status": "approved", "not_when": "예외"
    }]});
    let prepared = ExperienceRecords::evaluate(&input).unwrap();
    assert_eq!(prepared["records"][0]["review_on"], "2000-02-29");
    assert_eq!(
        prepared["records"][0]["digest"],
        "a569e87e41d9f6ca283a017ad01cc0ed08025c3b1daf3af8bd12ccb980f69ec9"
    );
    input["today"] = json!("2100-02-28");
    let prepared = ExperienceRecords::evaluate(&input).unwrap();
    assert_eq!(prepared["records"][0]["review_on"], "2100-03-01");
    input["today"] = json!("9999-12-31");
    assert!(ExperienceRecords::evaluate(&input).is_none());
}

#[test]
fn fixture_diagnostics_prioritize_records_then_references_then_cases() {
    let mut fixture = batch();
    fixture["schema_version"] = json!(1);
    fixture["description"] = json!("Synthetic fixture.");
    fixture["records"][0]["replaces"] = json!(A);
    fixture["records"][1]["id"] = json!(A);
    fixture["cases"][0]["target_paths"] = Value::Null;
    let error = |value: &Value| ExperienceFixture::validate(value).unwrap_err();
    assert_eq!(
        error(&fixture),
        "record ids must be unique 16-character lowercase hex strings"
    );
    fixture["records"][1]["id"] = json!(B);
    assert_eq!(
        error(&fixture),
        "replaces must reference another fixture record"
    );
    fixture["records"][0]["replaces"] = json!(B);
    assert_eq!(
        error(&fixture),
        "target_paths must contain nonempty printable strings"
    );
}

#[test]
fn counts_raw_unicode_payload_characters_including_literal_escapes() {
    let raw = r#"{"id": "0000000000000002", "text": "한국 🚀 é \u0041"}"#;
    let result = ExperienceMetrics::evaluate(&json!({"observations": [
        [batch()["cases"][0], [A, B], [B], [raw]]
    ]}))
    .unwrap();
    assert_eq!(result["total_payload_characters"], 52);
    assert_eq!(result["metrics"]["payload_characters"], 52);
}

#[test]
fn batch_terms_follow_row_positions_and_query_scope_without_leaking_between_fixtures() {
    use crate::memory_recall::MemoryRecall;
    let row = |scope: &str, body: &str| {
        json!({"id": A, "scope":scope,"body":body,
        "status":"active", "source":"docs","review_on":"2027-01-01"})
    };
    let rows = [
        row("all", "alpha"),
        row("task", "beta"),
        row("review", "gamma"),
    ];
    let day = "2026-11-15";
    let mut rank = MemoryRecall::ranker(&rows, day, true);
    for (scope, query) in [
        ("task", "alpha"),
        ("task", "beta"),
        ("review", "gamma"),
        ("task", " "),
        ("task", "alpha"),
        ("bad scope", "alpha"),
    ] {
        assert_eq!(
            rank(scope, query),
            MemoryRecall::rank(scope, day, query, &rows)
        );
    }
    assert_eq!(rank("task", "alpha"), Some(vec![]));
    assert_eq!(rank("task", "beta"), Some(vec![1, 0]));
    let other = [row("all", "alpha")];
    let mut separate = MemoryRecall::ranker(&other, day, true);
    assert_eq!(separate("task", "beta"), Some(vec![]));
    assert_eq!(separate("task", "alpha"), Some(vec![0]));
}

#[test]
fn shared_projection_resets_each_case_budget_and_rejects_invalid_rows() {
    let mut input = batch();
    input["limits"]["items"] = json!(1);
    let mut second = input["cases"][0].clone();
    second["id"] = json!("other");
    second["request"] = json!("second");
    input["cases"].as_array_mut().unwrap().push(second);
    let result = ExperienceCli::evaluate(input.clone()).unwrap();
    assert_eq!(result["cases"][0]["rendered_ids"], json!([A]));
    assert_eq!(result["cases"][1]["rendered_ids"], json!([B]));
    input["limits"]["previous"] = json!(0);
    assert!(ExperienceCli::evaluate(input.clone()).is_none());
    input["cases"] = json!([]);
    assert_eq!(ExperienceCli::evaluate(input).unwrap()["case_count"], 0);
}

#[test]
fn evaluation_keeps_ranking_when_unicode_budget_skips_the_first_row() {
    let mut request = batch();
    request["records"][0]["body"] = json!("큰 기록 🚀 ".repeat(12));
    request["records"][1]["body"] = json!("짧은 기록 🚀");
    request["cases"][0]["request"] = json!("");
    request["limits"] = json!({"items": 1, "chars": 103, "previous": 40});
    let result = ExperienceCli::evaluate(request).unwrap();
    assert_eq!(result["cases"][0]["ranked_ids"], json!([A, B, C]));
    assert_eq!(result["cases"][0]["rendered_ids"], json!([B]));
    assert_eq!(result["total_payload_characters"], 103);
    assert_eq!(result["metrics"]["recall"], 0.5);
}

#[test]
fn evaluation_declines_the_entire_batch_for_unsupported_profiles() {
    let mut request = batch();
    request["unicode"] = json!("unsupported");
    assert!(ExperienceCli::evaluate(request).is_none());
    let mut request = batch();
    request["cases"].as_array_mut().unwrap().push(json!({
        "id": "unsupported", "category": "listing", "scope": null, "expected_relevant": []
    }));
    assert!(ExperienceCli::evaluate(request).is_none());
}

#[test]
fn fixture_snapshot_preserves_original_bytes_and_declines_directories() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let path = root.join("tests/fixtures/project-memory-experience-cases.json");
    let (fixture, bytes) = ExperienceFixture::decode(path.as_os_str(), 640, false)
        .unwrap()
        .unwrap();
    assert_eq!(bytes, std::fs::read(&path).unwrap());
    assert_eq!(fixture, serde_json::from_slice::<Value>(&bytes).unwrap());
    assert!(ExperienceFixture::decode(root.as_os_str(), 640, false).is_none());
}

#[test]
fn combined_report_keeps_checked_in_limitations_and_rooted_provenance() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let path = root.join("tests/fixtures/project-memory-experience-cases.json");
    let fixture = ExperienceFixture::load(path.as_os_str(), 640)
        .unwrap()
        .unwrap();
    let mut evaluation = batch();
    evaluation["records"] = fixture["records"].clone();
    evaluation["cases"] = fixture["cases"].clone();
    let mut request = json!({"fixture": path, "evaluation": evaluation});
    let response = ExperienceCli::complete(&root, request.clone()).unwrap();
    for key in ["records", "cases"] {
        let mut stale = request.clone();
        stale["evaluation"][key].as_array_mut().unwrap().reverse();
        assert!(ExperienceCli::complete(&root, stale).is_none());
    }
    let mut direct = json!({
        "fixture":path, "engine":root.join("scripts/agent_project_memory.py"),
        "today":"2024-02-29", "unicode":MemoryTerms::version(), "digit_limit":640
    });
    assert_eq!(
        ExperienceCli::complete(&root, direct.clone()),
        Some(response.clone())
    );
    let mut custom = direct.clone();
    custom["fixture"] = json!(path.canonicalize().unwrap());
    // The old five-field schema is still confined to the default spelling.
    assert!(ExperienceCli::complete(&root, custom.clone()).is_none());
    custom["case_ids"] = json!(true);
    let mut checked = ExperienceCli::complete(&root, custom.clone()).unwrap();
    let ids: Vec<_> = fixture["cases"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| c["id"].clone())
        .collect();
    assert_eq!(
        checked.as_object_mut().unwrap().remove("case_ids"),
        Some(Value::Array(ids))
    );
    assert_eq!(checked, response);
    for (key, bad) in [
        ("case_ids", json!(false)),
        ("case_ids", json!(1)),
        ("engine", json!("alternate")),
        ("unicode", json!("other")),
        ("extra", json!(true)),
    ] {
        let mut invalid = custom.clone();
        invalid[key] = bad;
        assert!(ExperienceCli::complete(&root, invalid).is_none());
    }
    direct["engine"] = json!("other/agent_project_memory.py");
    assert!(ExperienceCli::complete(&root, direct).is_none());
    let text = response["text"].as_str().unwrap();
    assert!(!text.ends_with('\n'));
    let report: Value = serde_json::from_str(text).unwrap();
    assert_eq!(response["evaluation_date"], "2024-02-29");
    assert_eq!(report["evaluation_date"], response["evaluation_date"]);
    assert_eq!(response["case_count"], 14);
    assert_eq!(report["metrics"]["payload_characters"], 1796);
    assert_eq!(report["total_payload_characters"], 2282);
    assert_eq!(
        report["cases"][9]["false_inclusions"],
        json!(["000000000000000c"])
    );
    assert_eq!(
        report["cases"][10]["missed_ids"],
        json!(["000000000000000e"])
    );
    let engine = root.join("scripts/agent_project_memory.py");
    assert_eq!(
        report["inputs"]["engine"]["path"],
        json!(engine.canonicalize().unwrap())
    );
    assert_eq!(
        report["inputs"]["fixture"]["path"],
        json!(path.canonicalize().unwrap())
    );
    request["engine"] = json!("alternate");
    assert!(ExperienceCli::complete(&root, request).is_none());
}

#[test]
fn streamed_observations_keep_unicode_counts_and_decline_late_invalid_rows() {
    let valid = json!([batch()["cases"][0], [A, B], [A], ["한😀e\u{301}"]]);
    let listing = json!([{"id":"list","category":"listing","expected_relevant":[]},
        [C],[C],["abc"]]);
    let mut request = json!({"observations":[valid,listing]});
    let result = ExperienceMetrics::evaluate(&request).unwrap();
    assert_eq!(result["metrics"]["payload_characters"], 4);
    assert_eq!(result["total_payload_characters"], 7);
    assert_eq!(result["cases"][1]["false_inclusions"], json!([C]));
    assert!(result["cases"][0].get("payloads").is_none());
    request["observations"][1][3] = json!([]);
    assert!(ExperienceMetrics::evaluate(&request).is_none());
    request["observations"][1][3] = json!(["a", "b"]);
    request["observations"][1][2] = json!([C, C]);
    assert!(ExperienceMetrics::evaluate(&request).is_none());
}

#[test]
fn owned_preparation_preserves_body_storage_and_rejects_invalid_offsets() {
    let mut request = batch();
    request["records"][0]["review_in_days"] = json!(1);
    let input = json!({"today": request["today"], "records": request["records"]});
    let expected = ExperienceRecords::evaluate(&input).unwrap();
    let body = request["records"][0]["body"].as_str().unwrap().as_ptr();
    ExperienceRecords::prepare_rows(request["records"].as_array_mut().unwrap(), "2024-02-29")
        .unwrap();
    assert_eq!(request["records"], expected["records"]);
    assert_eq!(
        request["records"][0]["body"].as_str().unwrap().as_ptr(),
        body
    );
    assert_eq!(input["records"][0]["review_in_days"], 1);
    let mut invalid = batch();
    invalid["records"][1]["review_in_days"] = json!(false);
    assert!(ExperienceCli::evaluate(invalid).is_none());
}
