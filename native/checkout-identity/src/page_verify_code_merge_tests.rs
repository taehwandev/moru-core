//! owner: combined local screen and code verdict fixtures; allowed imports: JSON and answer probe;
//! forbidden imports: filesystem, browser, judge, network and provider;
//! callers/tests: judge_any, CodeEvidenceTests and AnswerBatchTests;
//! verification: citation grounding before reconciliation, order, truncation and declines.
use super::probe;
use serde_json::{json, Value};

fn request(visual: &str, answers: Value) -> Value {
    json!({"kind":"code-combined","ids":["a"],"screens":[[visual,"seen"]],"answer":answers.to_string()})
}

#[test]
fn joint_plan_validates_missing_ids_and_reuses_grounded_decisions_for_distinct_screens() {
    let ids: Vec<_> = (0..2047)
        .map(|i| i.to_string())
        .chain(["0".to_string()])
        .collect();
    let mut lengths = vec![json!(["pass", 591]); 2047];
    lengths.push(json!(["fail", 5]));
    let answers: Vec<_> = (0..2048)
        .map(|i| {
            json!({"id":i.to_string(),"verdict":"fail",
        "reason":"bug","evidence":"a.js:1"})
        })
        .collect();
    let mut data = json!({"kind":"code-repeated","ids":ids,"max_output_bytes":400000,
        "screens":{"lengths":lengths},"unmatched":["2047"],
        "answer":{"stream":serde_json::to_string(&answers).unwrap()}});
    let result = probe(&data).unwrap();
    let row = &result["rows"][0];
    assert_eq!(row["votes"][0]["indices"].as_array().unwrap().len(), 2048);
    assert_eq!(row["plan"][0]["take"], json!([0, 0, 6, 3, 2, 6, 1]));
    assert_eq!(
        row["plan"][1],
        json!({"indices":[2047],"verdict":"fail","take":[9,5,9,3,2,6,1]})
    );
    data["answer"] = json!(json!([answers[0]]).to_string());
    let result = probe(&data).unwrap();
    assert_eq!(
        result["rows"][0]["plan"][1]["take"],
        json!([9, 591, 0, 0, 0, 0, 0])
    );
    for bad in [json!({"id":"2047","verdict":{}}), json!({"id":[]})] {
        data["answer"] = json!(json!([bad]).to_string());
        assert!(probe(&data).is_none());
    }
    data["answer"] = json!("[]");
    for width in [json!(592), json!(true), json!(-1)] {
        data["screens"]["lengths"][0][1] = width;
        assert!(probe(&data).is_none());
    }
}

#[test]
fn expanded_merge_counts_unmatched_ids_against_the_same_limit() {
    let ids: Vec<_> = (0..4095).map(|i| i.to_string()).collect();
    let mut input = json!({"kind":"code-combined","ids":ids, "unmatched":["other"],
        "screens":vec![json!(["pass","seen"]);4095],
        "answer":json!([{"id":"4094","verdict":"fail","evidence":"a.js:1"}]).to_string()});
    assert!(probe(&input).is_none());
    input["max_output_bytes"] = json!(400000);
    let result = probe(&input).unwrap();
    assert_eq!(result["rows"].as_array().unwrap().len(), 4095);
    assert_eq!(result["rows"][4094]["verdict"], "fail");
    input["unmatched"] = json!(["other", "extra"]);
    assert!(probe(&input).is_none());
}

#[test]
fn missing_screens_validate_code_without_inventing_rows() {
    let mut input = request(
        "pass",
        json!([{"id":"a","verdict":"pass"},{"id":"b","verdict":"fail","evidence":"x.js:1"}]),
    );
    input["unmatched"] = json!(["b"]);
    let result = probe(&input).unwrap();
    assert_eq!(result["rows"].as_array().unwrap().len(), 1);
    assert_eq!(result["rows"][0]["id"], "a");
    for bad in [json!(["a"]), json!(["b", "b"]), json!([]), json!([1])] {
        input["unmatched"] = bad;
        assert!(probe(&input).is_none());
    }
    input["unmatched"] = json!(["b"]);
    input["answer"] = json!(json!([{"id":"b","verdict":[]}]).to_string());
    assert!(probe(&input).is_none());
}

#[test]
fn large_repeated_screens_retain_individual_reasons_and_bound_output() {
    let mut input = json!({"kind":"code-repeated","ids":vec!["a";1024],
        "screens":vec![json!(["pass","seen"]);1024],
        "answer":json!([{"id":"a","verdict":"fail","evidence":"a.js:1"}]).to_string()});
    input["screens"][1023] = json!(["fail", "last"]);
    let result = probe(&input).unwrap();
    assert_eq!(result["rows"][0]["reason"], "code:  [a.js:1]");
    assert_eq!(
        result["rows"][1023]["reason"],
        "screens: last | code:  [a.js:1]"
    );
    input["answer"] = json!([{"id":"a","verdict":"fail","reason":"한".repeat(300),
        "evidence":"a.js:1"}])
    .to_string()
    .into();
    assert!(probe(&input).is_none());
}

#[test]
fn cited_code_failure_overrides_visual_pass() {
    let input = request(
        "pass",
        json!([{"id":"a","verdict":"fail","reason":"reversed","evidence":"app.js:4"}]),
    );
    assert_eq!(
        probe(&input),
        Some(json!({"rows":[{"id":"a","verdict":"fail","reason":"code: reversed [app.js:4]"}]}))
    );
}

#[test]
fn bare_code_failure_is_downgraded_before_comparison() {
    let input = request(
        "pass",
        json!([{"id":"a","verdict":"fail","reason":"no line"}]),
    );
    assert_eq!(probe(&input).unwrap()["rows"][0]["reason"], "screens: seen");
}

#[test]
fn positive_code_does_not_erase_an_observed_failure() {
    let input = request("fail", json!([{"id":"a","verdict":"pass"}]));
    assert_eq!(
        probe(&input).unwrap()["rows"][0],
        json!({"id":"a","verdict":"fail","reason":"screens: seen"})
    );
}

#[test]
fn matching_verdicts_preserve_both_reasons_in_order() {
    let input = request(
        "pass",
        json!([{"id":"a","verdict":"pass","reason":"ok","evidence":"src:1"}]),
    );
    assert_eq!(
        probe(&input).unwrap()["rows"][0]["reason"],
        "screens: seen | code: ok [src:1]"
    );
}

#[test]
fn missing_code_answer_retains_the_unobserved_pair() {
    let input = request("unobserved", json!([]));
    assert_eq!(
        probe(&input).unwrap()["rows"][0],
        json!({
            "id":"a","verdict":"unobserved","reason":"screens: seen | code:  []"
        })
    );
}

#[test]
fn last_answer_per_id_wins_in_requested_order() {
    let mut input = request(
        "pass",
        json!([
            {"id":"b","verdict":"pass"},{"id":"a","verdict":"pass"},
            {"id":"b","verdict":"fail","evidence":"b.js:4"}
        ]),
    );
    input["ids"] = json!(["a", "b"]);
    input["screens"] = json!([["unobserved", "missing"], ["pass", "ok"]]);
    let rows = probe(&input).unwrap();
    assert_eq!(
        rows["rows"][0],
        json!({"id":"a","verdict":"pass","reason":"code:  []"})
    );
    assert_eq!(
        rows["rows"][1],
        json!({"id":"b","verdict":"fail","reason":"code:  [b.js:4]"})
    );
}

#[test]
fn visual_prefix_never_hides_a_stronger_code_verdict() {
    let mut input = request(
        "pass",
        json!([{"id":"a","verdict":"fail","reason":"missing","evidence":"a.js:2"}]),
    );
    input["screens"][0][1] = json!("界".repeat(4096));
    let result = probe(&input).unwrap();
    assert_eq!(result["rows"][0]["reason"], "code: missing [a.js:2]");
    input["screens"][0][0] = json!("fail");
    let result = probe(&input).unwrap();
    assert_eq!(
        result["rows"][0]["reason"],
        json!(format!("screens: {}", "界".repeat(591)))
    );
}

#[test]
fn citation_is_checked_before_both_character_caps() {
    let input = request(
        "fail",
        json!([{"id":"a","verdict":"fail","reason":"界".repeat(301),
        "evidence":format!("{} app.js:3", "x".repeat(300))}]),
    );
    let merged = probe(&input).unwrap();
    let text = merged["rows"][0]["reason"].as_str().unwrap();
    assert_eq!(text.chars().count(), 600);
    assert!(text.starts_with(&format!("screens: seen | code: {} [xxx", "界".repeat(300))));
}

#[test]
fn unicode_citation_grounds_code_failure() {
    let input = request(
        "pass",
        json!([{"id":"a","verdict":"fail","evidence":"화면.ts:٢"}]),
    );
    assert_eq!(probe(&input).unwrap()["rows"][0]["verdict"], "fail");
}

#[test]
fn malformed_visual_decisions_cannot_be_partially_combined() {
    let mut input = request("pass", json!([]));
    for screens in [
        json!([]),
        json!([["pass", false]]),
        json!([["other", "ok"]]),
        json!([["pass", "ok", "private"]]),
        json!([["pass", "x".repeat(4097)]]),
    ] {
        input["screens"] = screens;
        assert!(probe(&input).is_none());
    }
    input["screens"] = json!([["pass", "ok"], ["fail", "seen"]]);
    input["ids"] = json!(["a", "a"]);
    assert!(probe(&input).is_none());
}

#[test]
fn repeated_screen_ids_keep_separate_reasons_for_the_same_code_answer() {
    let mut input = request(
        "pass",
        json!([
            {"id":"a","verdict":"pass"},
            {"id":"a","verdict":"fail","evidence":"app.js:2","reason":"missing"}
        ]),
    );
    input["kind"] = json!("code-repeated");
    assert!(probe(&input).is_none());
    input["ids"] = json!(["a", "a"]);
    input["screens"] = json!([["pass", "ok"], ["fail", "hidden"]]);
    let rows = probe(&input).unwrap();
    assert_eq!(
        rows["rows"],
        json!([
            {"id":"a","verdict":"fail","reason":"code: missing [app.js:2]"},
            {"id":"a","verdict":"fail","reason":"screens: hidden | code: missing [app.js:2]"}
        ])
    );
    input["screens"] = json!([["pass", "ok"]]);
    assert!(probe(&input).is_none());
}
