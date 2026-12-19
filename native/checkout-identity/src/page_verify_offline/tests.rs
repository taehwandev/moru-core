//! owner: offline page decision fixtures; allowed imports: the production probe and serde_json;
//! forbidden imports: providers, browser, filesystem and network;
//! callers/tests: page_verify_offline unit tests ported from tests/test_page_verify.py;
//! verification: direct typed envelopes, precedence, output ordering, and unsupported input.

use super::probe;
use serde_json::json;

#[test]
fn basic_round_settles_input_after_observer_failure() {
    let mut input = json!({
        "items":[{"id":"loads-clean"},{"id":"action-responds"},{"id":"input-reaches-controls"}],
        "steps":[{"label":"initial"}], "first_console_error":"boom", "invisible_blockers":[],
        "has_primary_action":false, "has_secondary_controls":false,
        "observer_error":null, "probed":true
    });
    let op = "page-verify-basic-round";
    let result = probe(op, &input).unwrap();
    assert_eq!(
        result["rows"],
        json!([
            {"id":"loads-clean","verdict":"fail","basis":"contradicted","reason":"initial: console error boom"},
            {"id":"action-responds","verdict":"fail","basis":"unverified",
             "reason":"unverified: no main action was found to use"},
            {"id":"input-reaches-controls","verdict":"pass",
             "reason":"no invisible element sat over the probed controls or scene"}
        ])
    );
    input["observer_error"] = json!("interrupted");
    let interrupted = probe(op, &input).unwrap();
    for index in [0, 1] {
        let row = &interrupted["rows"][index];
        assert_eq!(row["basis"], "unverified");
        assert_eq!(row["reason"], "unverified: observer failed: interrupted");
    }
    assert_eq!(interrupted["rows"][2], result["rows"][2]);
    input["probed"] = json!(1);
    assert!(probe(op, &input).is_none());
    input["probed"] = json!(true);
    input["items"][1]["id"] = json!("loads-clean");
    assert!(probe(op, &input).is_none());
}

#[test]
fn floor_groups_console_pointer_and_action_failures_in_check_order() {
    let mut input = json!({
        "items":[{"id":"action-responds"},{"id":"input-reaches-controls"},
                 {"id":"no-console-errors"},{"id":"loads-clean"}],
        "steps":[{"label":"initial","text":"READY"},{"label":"late-t75s","text":"READY"}],
        "first_console_error":"🧪".repeat(200), "invisible_blockers":["🧪".repeat(500)],
        "has_primary_action":true, "has_secondary_controls":true
    });
    let op = "page-verify-floor-results";
    let result = probe(op, &input).unwrap();
    let rows = result["rows"].as_array().unwrap();
    let ids: Vec<_> = rows.iter().map(|row| row["id"].as_str().unwrap()).collect();
    assert_eq!(
        ids,
        [
            "no-console-errors",
            "loads-clean",
            "input-reaches-controls",
            "action-responds"
        ]
    );
    assert_eq!(
        rows[0]["reason"],
        format!("late-t75s: console error {}", "🧪".repeat(160))
    );
    assert_eq!(rows[2]["reason"], "🧪".repeat(400));
    input["has_secondary_controls"] = json!(false);
    assert_eq!(probe(op, &input).unwrap()["rows"], json!(&rows[..3]));
}

#[test]
fn basic_results_use_last_failure_for_duplicate_ids() {
    let input = json!({
        "items":[{"id":"action-responds","claim":"action"},{"id":"other"}],
        "observer_error":"", "has_primary_action":false,
        "failures":[{"id":"action-responds","verdict":"fail","reason":"first"},
                    {"id":"action-responds","verdict":"fail","reason":"last"}]
    });
    assert_eq!(
        probe("page-verify-basic-results", &input).unwrap(),
        json!({"rows":[
            input["failures"][1], {"id":"other","verdict":"pass","reason":"no basic problem observed"}
        ]})
    );
}

#[test]
fn normalization_preserves_explicit_failure_basis_and_clips_by_character() {
    let input = json!({"settled":[
        {"id":"missing","verdict":"unobserved","reason":"🧪".repeat(400),"basis":"unchecked"},
        {"id":"error","verdict":"fail","reason":"observed"},
        {"id":"pending","verdict":"fail","basis":"unchecked","reason":"pending"}
    ]});
    assert_eq!(
        probe("page-verify-normalize-verdicts", &input).unwrap(),
        json!({"rows":[
            {"id":"missing","verdict":"fail","basis":"unverified","reason":format!("unverified: {}", "🧪".repeat(388))},
            {"id":"error","verdict":"fail","basis":"contradicted","reason":"observed"},
            input["settled"][2]
        ]})
    );
}

#[test]
fn cited_code_failure_wins_and_visible_pass_beats_unobserved_code() {
    let input = json!({
        "results":[{"id":"faces","verdict":"unobserved","reason":"sparse screens"},
                   {"id":"rest","verdict":"pass","reason":"initial looks idle"},
                   {"id":"plain","verdict":"pass","reason":"ok"}],
        "code":{"faces":{"verdict":"fail","reason":"reversed","evidence":"f.js:1"},
                "rest":{"verdict":"unobserved","reason":"n/a","evidence":""}}
    });
    assert_eq!(
        probe("page-verify-combine-verdicts", &input).unwrap(),
        json!({"rows":[
            {"id":"faces","verdict":"fail","reason":"code: reversed [f.js:1]"},
            {"id":"rest","verdict":"pass","reason":"screens: initial looks idle"},
            input["results"][2]
        ]})
    );
}

#[test]
fn input_reach_distinguishes_clear_blocked_and_missing_probes() {
    let op = "page-verify-settle-input-items";
    let mut input = json!({
        "results":[{"id":"input-reaches-controls","verdict":"unobserved","reason":"judge"}],
        "invisible_blockers":[], "probed":true
    });
    assert_eq!(probe(op, &input).unwrap()["rows"][0]["verdict"], "pass");
    input["invisible_blockers"] = json!(["invisible <div.shortcut-row>"]);
    assert_eq!(probe(op, &input).unwrap()["rows"][0]["verdict"], "fail");
    input["invisible_blockers"] = json!([]);
    input["probed"] = json!(false);
    assert_eq!(
        probe(op, &input).unwrap()["rows"][0]["verdict"],
        "unobserved"
    );
}

#[test]
fn timeline_citations_require_a_recorded_timeline() {
    let mut input = json!({"labels":["initial"], "has_timeline":false,
        "citations":["timeline@26.6s","made-up-step","initial"]});
    let op = "page-verify-citation-flags";
    assert_eq!(
        probe(op, &input).unwrap()["flags"],
        json!([false, false, true])
    );
    input["has_timeline"] = json!(true);
    assert_eq!(
        probe(op, &input).unwrap()["flags"],
        json!([true, false, true])
    );
}

#[test]
fn code_citation_requires_both_file_and_line() {
    let input =
        json!({"citations":["flight.js:244 matrix.lookAt(o, t)", "", "flight.js", "line:244"]});
    let result = probe("page-verify-code-citation-flags", &input).unwrap();
    assert_eq!(result["flags"], json!([true, false, false, false]));
}

#[test]
fn sample_limits_unique_frames_in_capture_order_and_keeps_duplicate_candidates() {
    let mut input = json!({"steps":[{"label":"late-0"},{"label":"initial"},
        {"label":"mobile-a"}],"limit":2,"late_limit":2});
    let sample = |v: &serde_json::Value| probe("page-verify-screenshot-sample", v).unwrap();
    assert_eq!(sample(&input)["indices"], json!([0, 1]));
    input["steps"][2]["label"] = json!("initial");
    assert_eq!(sample(&input)["indices"], json!([0, 1, 2]));
}

#[test]
fn identical_late_frames_do_not_consume_picture_slots() {
    let mut steps = vec![json!({"label":"initial"})];
    for time in [14, 20, 28, 38, 50, 62, 107, 152] {
        steps.push(json!({"label":format!("late-t{time}s"), "text":format!("T+{time}")}));
    }
    for time in (197..600).step_by(45) {
        steps.push(json!({"label":format!("late-t{time}s"), "text":"DONE"}));
    }
    let input = json!({"steps":steps,"limit":16,"late_limit":5});
    let result = probe("page-verify-screenshot-sample", &input).unwrap();
    assert_eq!(result["indices"], json!([0, 1, 3, 5, 7, 9]));
}

#[test]
fn timeline_retains_only_changes_including_digits() {
    let input = json!({"samples":[
        {"seconds":"1","text":"ALT 1"},{"seconds":"1.5","text":"ALT 1"},
        {"seconds":"2","text":"ALT 5"}
    ]});
    let result = probe("page-verify-timeline-text", &input).unwrap();
    assert_eq!(result["text"], "- 1s: ALT 1\n- 2s: ALT 5");
}
