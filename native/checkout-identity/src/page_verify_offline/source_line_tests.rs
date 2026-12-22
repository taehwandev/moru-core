//! owner: source packet projection fixtures; allowed imports: projection and serde_json;
//! forbidden imports: filesystem, providers, browser and network;
//! callers/tests: collect_source, CodeEvidenceTests and OfflineProbeCallerTests;
//! verification: splitlines parity, numbering, whole-file budgets and compatibility.

use super::{render, MAX_INPUT, MAX_ROWS, SOURCE_LIMIT};
use serde_json::{json, Value};

fn packet(rows: Value) -> Option<Value> {
    render("page-verify-source-packet", &json!({"rows":rows}))
}

fn text(source: &str) -> String {
    packet(json!([{"name":"a.js","text":source}])).unwrap()["text"]
        .as_str()
        .unwrap()
        .to_owned()
}

#[test]
fn mixed_newlines_preserve_blank_lines_and_collapse_crlf() {
    assert_eq!(text("a\r\n\r\nb\rc\n"), "=== a.js\n1: a\n2: \n3: b\n4: c");
}

#[test]
fn vertical_tab_form_feed_and_record_separators_split_but_unit_separator_does_not() {
    assert_eq!(
        text("a\x0bb\x0cc\x1cd\x1de\x1ef\x1fg"),
        "=== a.js\n1: a\n2: b\n3: c\n4: d\n5: e\n6: f\x1fg"
    );
}

#[test]
fn empty_file_differs_from_one_blank_line() {
    assert_eq!(text(""), "=== a.js\n");
    assert_eq!(text("\n"), "=== a.js\n1: ");
    assert_eq!(text("\n\n"), "=== a.js\n1: \n2: ");
}

#[test]
fn trailing_spaces_tabs_and_unterminated_last_line_survive() {
    assert_eq!(text(" \t\n\tb  "), "=== a.js\n1:  \t\n2: \tb  ");
}

#[test]
fn legacy_rows_and_raw_text_keep_order_and_restart_numbering() {
    let rows = json!([
        {"name":"a.ts","text":"one\ntwo"},
        {"name":"b.js","lines":["한글", "", "ω"]},
        {"name":"c.ts","text":"end\n"}
    ]);
    assert_eq!(
        packet(rows),
        Some(json!({
            "text":"=== a.ts\n1: one\n2: two\n=== b.js\n1: 한글\n2: \n3: ω\n=== c.ts\n1: end"
        }))
    );
}

#[test]
fn exact_limit_is_measured_in_characters_without_headers() {
    let tail = "x".repeat(SOURCE_LIMIT - 7);
    let rows = json!([
        {"name":"wide.ts","lines":["界"]},
        {"name":"tail.js","text":tail},
        {"name":"extra.ts","text":"x"},
        {"name":"empty.js","text":""}
    ]);
    assert_eq!(
        packet(rows).unwrap()["text"],
        format!("=== wide.ts\n1: 界\n=== tail.js\n1: {tail}\n=== empty.js\n")
    );
}

#[test]
fn overflow_does_not_spend_any_of_the_later_files_budget() {
    let tail = "x".repeat(SOURCE_LIMIT - 3);
    let rows = json!([
        {"name":"too.ts","text":format!("first\n{tail}")},
        {"name":"fits.ts","text":tail}
    ]);
    assert_eq!(
        packet(rows).unwrap()["text"],
        format!("=== fits.ts\n1: {tail}")
    );
}

#[test]
fn line_number_width_is_part_of_the_limit() {
    let body = format!("{}{}", "\n".repeat(9), "x".repeat(SOURCE_LIMIT - 40));
    assert!(text(&body).contains("\n10: x"));
    assert_eq!(text(&format!("{body}x")), "");
}

#[test]
fn unicode_lines_match_legacy_rows_and_keep_character_budgets() {
    let raw = "화면\u{85}\u{2028}😀\u{2029}Ω\r\n";
    let legacy = packet(json!([{"name":"a.js","lines":["화면","","😀","Ω"]}])).unwrap();
    assert_eq!(text(raw), legacy["text"].as_str().unwrap());
    let full = format!("界{}", "x".repeat(SOURCE_LIMIT - 4));
    assert_eq!(text(&full), format!("=== a.js\n1: {full}"));
    assert_eq!(text(&format!("{full}界")), "");
}

#[test]
fn ambiguous_rows_decline_without_partial_output() {
    for row in [
        json!({"name":"b.js","text":"x","lines":[]}),
        json!({"name":"b.js","lines":["valid",null]}),
        json!({"name":"b.js","text":false}),
        json!({"name":"b.js","extra":"unknown"}),
    ] {
        assert!(packet(json!([{"name":"a.ts","text":"yes"},row])).is_none());
    }
}

#[test]
fn row_and_encoded_input_caps_still_apply() {
    assert!(packet(json!(vec![json!({"name":"x","text":""}); MAX_ROWS + 1])).is_none());
    assert!(packet(json!([{"name":"x","text":"\n".repeat(MAX_INPUT / 2)}])).is_none());
}

#[test]
fn prefix_accounts_only_for_numbered_bodies_and_preserves_empty_files() {
    let mut payload = json!({"prefix":true,"rows":[
        {"name":"a.ts","text":"界"},
        {"name":"skip.js","text":"x".repeat(SOURCE_LIMIT)},
        {"name":"empty.js","text":""},
        {"name":"end.js","text":"ok"}
    ]});
    let op = "page-verify-source-packet";
    assert_eq!(
        render(op, &payload),
        Some(json!({
            "text":"=== a.ts\n1: 界\n=== empty.js\n\n=== end.js\n1: ok",
            "included":[0,2,3],"used":9
        }))
    );
    payload["prefix"] = json!(1);
    assert!(render(op, &payload).is_none());
}

#[test]
fn continuation_charges_only_new_bodies_and_skips_oversized_rows() {
    let op = "page-verify-source-packet";
    let mut input = json!({"prefix":true,"prior":SOURCE_LIMIT-4,"rows":[
        {"name":"skip.ts","text":"ab"},{"name":"ok.ts","text":"界"}
    ]});
    assert_eq!(
        render(op, &input),
        Some(json!({
            "text":"=== ok.ts\n1: 界","included":[1],"used":4
        }))
    );
    for invalid in [json!(true), json!(-1), json!(SOURCE_LIMIT + 1)] {
        input["prior"] = invalid;
        assert!(render(op, &input).is_none());
    }
}

#[test]
fn skipped_bodies_preserve_the_prior_and_admit_later_empty_headers() {
    let op = "page-verify-source-packet";
    let mut payload = json!({"prefix":true,"rows":[[280000]]});
    assert_eq!(
        render(op, &payload),
        Some(json!({"numbers":[],"included":[],"used":0}))
    );
    payload["rows"] = json!([[210000], [2, 2], [0, 0]]);
    assert_eq!(
        render(op, &payload),
        Some(json!({
            "numbers":["1: ","2: "],"included":[1,2],"used":9
        }))
    );
    payload["prior"] = json!(SOURCE_LIMIT);
    assert_eq!(
        render(op, &payload),
        Some(json!({"numbers":[],"included":[2],"used":0}))
    );
    for invalid in [
        json!([true]),
        json!([SOURCE_LIMIT]),
        json!([-1]),
        json!([MAX_INPUT]),
    ] {
        payload["rows"][0] = invalid;
        assert!(render(op, &payload).is_none());
    }
}

#[test]
fn width_plan_shares_numbering_without_charging_skipped_files_or_headers() {
    let op = "page-verify-source-packet";
    let mut payload = json!({"prefix":true,"prior":SOURCE_LIMIT-44,"rows":[
        [10,5], [10,0], [1,2], [0,0], [1,1]
    ]});
    let numbers: Vec<_> = (1..=10).map(|n| format!("{n}: ")).collect();
    assert_eq!(
        render(op, &payload),
        Some(json!({"numbers":numbers,"included":[1,3,4],"used":44}))
    );
    for invalid in [
        json!([0, 1]),
        json!([true, 3]),
        json!([2, -1]),
        json!([1, 2, 3]),
        json!([MAX_INPUT, 2]),
        json!({"name":"x","text":"not a count"}),
    ] {
        payload["rows"][2] = invalid;
        assert!(render(op, &payload).is_none());
    }
    assert!(packet(json!([[2, 3]])).is_none());
    let full = json!({"prefix":true,"rows":[[SOURCE_LIMIT,0],[1,2]]});
    let result = render(op, &full).unwrap();
    assert_eq!(result["included"], json!([1]));
    assert!(result["numbers"].as_array().unwrap().len() < SOURCE_LIMIT / 3);
}
