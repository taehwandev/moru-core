//! owner: offline evidence view fixtures; allowed imports: serde_json and the real page probe;
//! forbidden imports: browser, network, providers and local state;
//! callers/tests: unit cases ported from test_page_verify and test_page_verify_native_callers;
//! verification: prompt text, frame order, sample boundaries and decline behavior.

use super::probe;
use serde_json::{json, Value};

const VIEW: &str = "page-verify-evidence-view";

fn step(label: &str) -> Value {
    json!({"label":label, "seconds":"0", "text":"", "overflow":null})
}

fn capture(steps: Vec<Value>) -> Value {
    json!({"steps":steps, "samples":[{"seconds":"1","text":"READY"}],
           "include_images":true, "limit":16, "late_limit":5})
}

#[test]
fn timeline_positions_stay_separate_from_frame_positions() {
    let mut input = capture(vec![step("initial"), step("later")]);
    input["samples"] = json!([0, 0, 1, 0]);
    let result = probe(VIEW, &input).unwrap();
    assert_eq!(result["timeline"], json!([0, 2, 3]));
    assert_eq!(result["indices"], json!([0, 1]));
    assert_eq!(result["text"], "- initial (0s): \n- later (0s): ");
    input["samples"][2] = json!(2);
    assert!(probe(VIEW, &input).is_none());
}

#[test]
fn short_capture_keeps_even_uncategorized_frames() {
    let input = capture(vec![step("initial"), step("t2s")]);
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(view["indices"], json!([0, 1]));
    assert_eq!(
        view["text"],
        "- initial (0s): \n- t2s (0s): \nTIMELINE:\n- 1s: READY"
    );
}

#[test]
fn text_only_check_keeps_the_evidence_without_image_indices() {
    let mut input = capture(vec![step("initial")]);
    input["include_images"] = json!(false);
    input["steps"][0]["text"] = json!("READY");
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(view["indices"], json!([]));
    assert_eq!(
        view["text"],
        "- initial (0s): READY\nTIMELINE:\n- 1s: READY"
    );
}

#[test]
fn controls_yield_space_to_default_views_and_final_mark() {
    let mut steps = vec![step("initial")];
    steps.extend([3, 6, 10].map(|t| step(&format!("default-view-t{t}s"))));
    steps.extend((0..8).map(|i| step(&format!("control-c{i}"))));
    steps.extend((14..21).map(|i| step(&format!("late-t{i}s"))));
    let view = probe(VIEW, &capture(steps)).unwrap();
    assert_eq!(
        view["indices"],
        json!([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 15, 16, 18])
    );
}

#[test]
fn required_frames_are_capped_in_recording_order() {
    let mut input = capture(vec![
        step("initial"),
        step("control-x"),
        step("pointer-before"),
        step("pointer-after"),
        step("mobile-initial"),
    ]);
    input["steps"][4]["overflow"] = json!("0");
    input["limit"] = json!(3);
    assert_eq!(probe(VIEW, &input).unwrap()["indices"], json!([0, 2, 3]));
}

#[test]
fn long_mission_spreads_late_pictures_through_the_end() {
    let mut steps = vec![step("initial")];
    steps.extend([3, 6, 10].map(|t| step(&format!("default-view-t{t}s"))));
    steps.extend((14..600).step_by(45).map(|t| step(&format!("late-t{t}s"))));
    let mut input = capture(steps);
    input["samples"] = json!([]);
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(view["indices"], json!([0, 1, 2, 3, 4, 7, 10, 14, 17]));
    assert!(view["text"]
        .as_str()
        .unwrap()
        .ends_with("TIMELINE:\n(none)"));
}

#[test]
fn timeline_thinning_preserves_both_endpoints() {
    let mut input = capture(vec![step("initial")]);
    input["samples"] = Value::Array(
        (0..300)
            .map(|i| json!({"seconds":(i*5).to_string(),"text":format!("ALT {i}")}))
            .collect(),
    );
    let view = probe(VIEW, &input).unwrap();
    let lines: Vec<_> = view["text"].as_str().unwrap().lines().collect();
    assert_eq!(lines.len(), 72);
    assert_eq!(lines[2], "- 0s: ALT 0");
    assert_eq!(lines[71], "- 1495s: ALT 299");
}

#[test]
fn leading_null_and_repeated_unicode_samples_are_omitted() {
    let mut input = capture(vec![step("initial")]);
    input["samples"] = json!([
        {"seconds":"0","text":null}, {"seconds":"0.5","text":"🧪".repeat(161)},
        {"seconds":"1","text":"🧪".repeat(161)}, {"seconds":"1.5","text":"ready"}
    ]);
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(
        view["text"],
        format!(
            "- initial (0s): \nTIMELINE:\n- 0.5s: {}\n- 1.5s: ready",
            "🧪".repeat(160)
        )
    );
}

#[test]
fn mobile_overflow_follows_the_clipped_step_and_is_required() {
    let mut input = capture(vec![step("mobile-1")]);
    assert!(probe(VIEW, &input).is_none());
    input["steps"][0]["overflow"] = json!("2");
    input["steps"][0]["text"] = json!("界".repeat(401));
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(
        view["text"],
        format!(
            "- mobile-1 (0s): {} [overflowX=2]\nTIMELINE:\n- 1s: READY",
            "界".repeat(400)
        )
    );
    input["steps"][0]["screenshot"] = json!("extra");
    assert!(probe(VIEW, &input).is_none());
}

#[test]
fn sample_returns_original_indices_and_declines_ambiguous_duplicates() {
    let mut steps = vec![step("initial"), step("control-menu")];
    for i in 0..7 {
        let mut frame = step(&format!("late-{i}"));
        frame["text"] = json!(i.to_string());
        steps.push(frame);
    }
    let mut repeated = step("late-repeated");
    repeated["text"] = json!("0");
    steps.insert(3, repeated);
    let mut input = capture(steps);
    input["limit"] = json!(6);
    assert_eq!(
        probe(VIEW, &input).unwrap()["indices"],
        json!([0, 2, 5, 6, 7, 9])
    );
    input["steps"][3]["label"] = json!("late-0");
    assert!(probe(VIEW, &input).is_none());
}

#[test]
fn touch_view_follows_desktop_controls_without_reordering() {
    let mut input = capture(vec![
        step("initial"),
        step("control-play"),
        step("ignored"),
        step("mobile-initial"),
        step("late-t14s"),
        step("ignored-end"),
    ]);
    input["steps"][3]["overflow"] = json!("0");
    input["limit"] = json!(5);
    input["late_limit"] = json!(2);
    assert_eq!(probe(VIEW, &input).unwrap()["indices"], json!([0, 1, 3, 4]));
}

#[test]
fn repeated_full_rows_expand_before_the_frame_limit() {
    let mut input = capture(vec![
        step("initial"),
        step("control-x"),
        step("control-x"),
        step("late-x"),
        step("late-y"),
    ]);
    input["limit"] = json!(4);
    input["late_limit"] = json!(2);
    input["row_refs"] = json!([0, 1, 1, 3, 4]);
    assert_eq!(probe(VIEW, &input).unwrap()["indices"], json!([0, 1, 2, 3]));
    input["row_refs"] = json!([0, 1, 2, 3, 4]);
    assert_eq!(probe(VIEW, &input).unwrap()["indices"], json!([0, 1, 3, 4]));
    for bad in [
        json!([0]),
        json!([0, 2, 2, 3, 4]),
        json!([0, 1, 0, 3, 4]),
        json!([0, 1, true, 3, 4]),
    ] {
        input["row_refs"] = bad;
        assert!(probe(VIEW, &input).is_none());
    }
}

#[test]
fn repeated_labels_with_distinct_text_can_be_sampled() {
    let mut input = capture(vec![
        step("initial"),
        step("late-view"),
        step("late-view"),
        step("late-view"),
    ]);
    input["limit"] = json!(3);
    input["late_limit"] = json!(2);
    for i in 1..=3 {
        input["steps"][i]["text"] = json!(i.to_string());
    }
    assert_eq!(probe(VIEW, &input).unwrap()["indices"], json!([0, 1, 3]));
    input["steps"][3]["text"] = json!("1");
    assert!(probe(VIEW, &input).is_none());
}

#[test]
fn equal_prefixes_keep_distinct_late_frames_and_skip_equal_full_text() {
    let mut input = capture(vec![step("late-a"), step("late-b"), step("late-c")]);
    input["limit"] = json!(2);
    for row in input["steps"].as_array_mut().unwrap() {
        row["text"] = json!("界".repeat(400));
    }
    input["text_ids"] = json!([1, 1, 2]);
    let view = probe(VIEW, &input).unwrap();
    assert_eq!(view["indices"], json!([0, 2]));
    assert!(view["text"].as_str().unwrap().contains(&"界".repeat(400)));
    for bad in [
        json!([1]),
        json!([1, 3, 2]),
        json!([0, 1, 2]),
        json!([1, true, 2]),
    ] {
        input["text_ids"] = bad;
        assert!(probe(VIEW, &input).is_none());
    }
    input["text_ids"] = json!([1, 1, 2]);
    input["steps"][1]["text"] = json!("different");
    assert!(probe(VIEW, &input).is_none());
}
