//! owner: offline timeline fixtures; allowed imports: JSON, timeline projection and page probe;
//! forbidden imports: filesystem, browser, network and provider;
//! callers/tests: judge_loaded, TimelineCitationTests and LongMissionSamplingTests;
//! verification: timestamp spelling, input admission and sampling before display.

use super::{super::probe, render};
use serde_json::{json, Value};

#[test]
fn identical_excerpts_use_full_text_identity_before_sampling() {
    let prefix = "界".repeat(160);
    let mut rows = vec![
        json!({"t":0,"excerpt":prefix}),
        json!({"t":1,"text_ref":0}),
        json!({"t":2,"excerpt":prefix}),
        json!({"t":3,"text_ref":0}),
        json!({"t":4,"text":prefix}),
    ];
    let expected = [0, 2, 3, 4].map(|t| format!("- {t}s: {prefix}")).join("\n");
    assert_eq!(render(&rows).unwrap()["text"], json!(expected));
    for invalid in [json!("short"), json!("x".repeat(161)), json!(true)] {
        rows[0]["excerpt"] = invalid;
        assert!(render(&rows).is_none());
    }
}

#[test]
fn evidence_view_accepts_numeric_observer_samples() {
    let input = json!({
        "steps":[{"label":"initial","seconds":"0","text":"Ready","overflow":null}],
        "samples":[{"t":0,"text":null},{"t":0.5,"text":"go"},{"t":1,"text":"done"}],
        "include_images":true,"limit":16,"late_limit":5
    });
    assert_eq!(
        probe("page-verify-evidence-view", &input).unwrap(),
        json!({"text":"- initial (0s): Ready\nTIMELINE:\n- 0.5s: go\n- 1s: done","indices":[0]})
    );
}

#[test]
fn integer_float_and_signed_zero_keep_python_spelling() {
    let samples = [
        json!({"t":-0.0,"text":"start"}),
        json!({"t":1,"text":"one"}),
        json!({"t":2.0,"text":"two"}),
        json!({"t":86399.9,"text":"end"}),
        json!({"t":86400,"text":"stop"}),
    ];
    assert_eq!(
        render(&samples).unwrap()["text"],
        "- -0.0s: start\n- 1s: one\n- 2.0s: two\n- 86399.9s: end\n- 86400s: stop"
    );
}

#[test]
fn legacy_timestamp_strings_are_opaque() {
    let sample = json!({"seconds":"1e-07","text":"tiny"});
    assert_eq!(render(&[sample]).unwrap()["text"], "- 1e-07s: tiny");
}

#[test]
fn repeated_text_does_not_consume_slots() {
    let mut samples = vec![json!({"t":1,"text":"same"}); 100];
    samples.push(json!({"t":101,"text":"change"}));
    samples.push(json!({"t":102,"text":"same"}));
    assert_eq!(
        render(&samples).unwrap()["text"],
        "- 1s: same\n- 101s: change\n- 102s: same"
    );
}

#[test]
fn differences_after_excerpt_boundary_still_count() {
    let prefix = "🧪".repeat(160);
    let samples = [
        json!({"t":0,"text":format!("{prefix}A")}),
        json!({"t":1,"text":format!("{prefix}B")}),
    ];
    assert_eq!(
        render(&samples).unwrap()["text"],
        format!("- 0s: {prefix}\n- 1s: {prefix}")
    );
}

#[test]
fn full_observer_capture_keeps_endpoints_and_interior_marks() {
    let samples: Vec<_> = (0..480)
        .map(|t| json!({"t":t,"text":t.to_string()}))
        .collect();
    let result = render(&samples).unwrap();
    let lines: Vec<_> = result["text"].as_str().unwrap().lines().collect();
    assert_eq!(lines.len(), 70);
    assert_eq!(lines[0], "- 0s: 0");
    assert_eq!(lines[34], "- 236s: 236");
    assert_eq!(lines[69], "- 479s: 479");
}

#[test]
fn null_is_only_supported_before_any_text() {
    let null = json!({"t":0,"text":null});
    assert_eq!(
        render(std::slice::from_ref(&null)).unwrap()["text"],
        "(none)"
    );
    assert!(render(&[json!({"t":0,"text":""}), null]).is_none());
}

#[test]
fn even_skipped_duplicates_require_bounded_tenths() {
    for t in [
        json!(-1),
        json!(86401),
        json!(0.25),
        json!(true),
        json!("1"),
    ] {
        assert!(render(&[json!({"t":0,"text":"ok"}), json!({"t":t,"text":"ok"})]).is_none());
    }
}

#[test]
fn malformed_rows_decline_instead_of_partial_projection() {
    for sample in [
        json!({"t":0,"text":"go","private":"extra"}),
        json!({"t":0,"seconds":"0"}),
        json!({"t":0,"text":[]}),
        json!({"seconds":0,"text":"go"}),
    ] {
        assert!(render(&[sample]).is_none());
    }
}

#[test]
fn admission_bound_counts_repeats() {
    let mut samples = vec![json!({"t":0,"text":"start"}); 4096];
    assert_eq!(render(&samples).unwrap()["text"], "- 0s: start");
    samples.push(json!({"t":1,"text":"start"}));
    assert!(render(&samples).is_none());
}

#[test]
fn recurring_text_uses_its_new_timestamp_and_never_follows_chains() {
    let samples = [
        json!({"t":0,"text":"start"}),
        json!({"t":1,"text_ref":0}),
        json!({"seconds":"2.5","text":"pause"}),
        json!({"t":3,"text_ref":0}),
    ];
    assert_eq!(
        render(&samples).unwrap()["text"],
        "- 0s: start\n- 2.5s: pause\n- 3s: start"
    );
    for invalid in [json!(1), json!(4), json!(-1), json!(true), json!(null)] {
        let mut rows = samples.to_vec();
        rows.push(json!({"t":4,"text_ref":invalid}));
        assert!(render(&rows).is_none());
    }
}
