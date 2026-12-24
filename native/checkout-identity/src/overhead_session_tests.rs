use super::*;
#[test]
fn assistant_ids_use_python_numeric_equality_and_usage_counts_once() {
    let text = concat!(
        "not-json\n[]\n",
        "{\"type\":\"assistant\",\"message\":{\"id\":1,\"usage\":{\"input_tokens\":\"١_٢\",\"output_tokens\":2.9}}}\n",
        "{\"type\":\"assistant\",\"message\":{\"id\":true,\"usage\":{\"input_tokens\":99}}}\n",
        "{\"type\":\"assistant\",\"message\":{\"id\":1.0}}\n",
        "{\"type\":\"assistant\",\"message\":{\"id\":NaN}}\n",
        "{\"type\":\"assistant\",\"message\":{\"id\":NaN}}\n"
    );
    let value =
        OverheadSession::measure("session.jsonl", text, &[], &[Json::Null, Json::Null]).unwrap();
    assert_eq!(value["row"]["assistant_turns"], 2);
    assert_eq!(value["row"]["tok_input"], 12);
    assert_eq!(value["row"]["tok_output"], 2);
    assert_eq!(value["row"]["tok_total"], 14);
    assert_eq!(value["row"]["project_dir"], "");
    assert_eq!(
        value["row"].as_object().unwrap().keys().next().unwrap(),
        "assistant_turns"
    );
    assert_eq!(
        value["shared"],
        json!({"notes":{},"denials":{},"hook_latency":{}})
    );
}
#[test]
fn windows_keep_first_cwd_and_compare_offsets_preserving_original_zone() {
    let text = concat!(
        "{\"cwd\":\"/core/project\",\"timestamp\":\"2026-11-06T09:00:00+09:00\",\"type\":\"assistant\",\"uuid\":\"old\"}\n",
        "{\"cwd\":\"/other\",\"timestamp\":\"2026-11-06T09:00:01.123+09:00\",\"type\":\"assistant\",\"uuid\":\"in\"}\n"
    );
    let value = OverheadSession::measure(
        "/tmp/project/session.jsonl",
        text,
        &["/core".into()],
        &[json!("2026-11-06T00:00:01+00:00"), Json::Null],
    )
    .unwrap();
    assert_eq!(value["row"]["assistant_turns"], 1);
    assert_eq!(value["row"]["cwd"], "/core/project");
    assert_eq!(value["row"]["moru_core"], true);
    assert_eq!(value["row"]["first_ts"], "2026-11-06T09:00:01.123000+09:00");
    assert_eq!(value["row"]["project_dir"], "project");
}
#[test]
fn long_streams_keep_the_original_offsets_of_equal_endpoints() {
    for reverse in [false, true] {
        let report = OverheadSession::measure_with("x", &[], &[Json::Null, Json::Null], |visit| {
            for i in 0..10_000 {
                let micros = if reverse { 10_000 - i } else { i + 1 };
                visit(&format!(
                    r#"{{"timestamp":"2026-12-01T09:00:00.{micros:06}+09:00"}}"#
                ))?;
            }
            visit(r#"{"timestamp":"2026-12-01T00:00:00.000001Z"}"#)?;
            visit(r#"{"timestamp":"2026-12-01T00:00:00.010000Z"}"#)
        })
        .unwrap();
        let row = &report["row"];
        assert_eq!(row["first_ts"], "2026-12-01T09:00:00.000001+09:00");
        assert_eq!(row["last_ts"], "2026-12-01T09:00:00.010000+09:00");
        let keys: Vec<_> = row
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect();
        assert!(keys
            .windows(4)
            .any(|w| w == ["cwd", "first_ts", "last_ts", "tools"]));
    }
}

#[test]
fn no_accepted_timestamps_leave_both_keys_null() {
    let window = [json!("2026-12-01T00:00:00Z"), Json::Null];
    for text in ["", r#"{"timestamp":"2026-11-30T23:59:59Z"}"#] {
        let report = OverheadSession::measure("x", text, &[], &window).unwrap();
        for field in ["first_ts", "last_ts"] {
            assert_eq!(report["row"].get(field), Some(&Json::Null));
        }
    }
}

#[test]
fn timestamp_invalid_and_unknown_grammar_are_distinct() {
    assert!(matches!(
        OverheadStamp::parse("2026-11-06T+00:00"),
        Some(None)
    ));
    assert!(matches!(OverheadStamp::parse("bad"), Some(None)));
    assert!(matches!(
        OverheadStamp::parse("2026-02-29T01:00:00"),
        Some(None)
    ));
    let expanded = env!("MORU_ISO_GRAMMAR") == "expanded";
    for clock in ["01:02:03.1", "010203", "01:02:03,123", "01:02:03+01"] {
        let raw = format!("2026-11-06T{clock}");
        assert_eq!(OverheadStamp::parse(&raw).unwrap().is_some(), expanded);
    }
    for clock in ["01.123", "01:02.123", "01:02:03:123456"] {
        let raw = format!("2026-11-06T{clock}");
        assert_eq!(OverheadStamp::parse(&raw).unwrap().is_some(), !expanded);
    }
    let fractional = OverheadStamp::parse("2026-11-06T01:02:03.100")
        .unwrap()
        .unwrap();
    assert_eq!(fractional.iso, "2026-11-06T01:02:03.100000");
    for suffix in ["", "+01:02:03", "-04:30:01.000123"] {
        let raw = format!("2026-11-06T01:02:03\0{suffix}");
        let parsed = OverheadStamp::parse(&raw).unwrap().unwrap();
        assert_eq!(parsed.iso, raw.replace('\0', ""));
    }
    for suffix in ["+01", "-0102", "+01:02:03.123", "-010203,123456"] {
        let raw = format!("2026-11-06T01:02:03\0{suffix}");
        let parsed = OverheadStamp::parse(&raw).unwrap();
        assert_eq!(parsed.is_some(), expanded);
        if let Some(stamp) = parsed {
            let plain = OverheadStamp::parse(&raw.replace('\0', ""))
                .unwrap()
                .unwrap();
            assert_eq!(stamp.iso, plain.iso);
            assert_eq!(stamp.ticks(), plain.ticks());
        }
    }
    assert!(OverheadStamp::parse("2026-11-06T01:02:03\0+01:02\0").is_none());
    assert!(matches!(
        OverheadStamp::parse("2026-11-06T01:0203"),
        Some(None)
    ));
    assert!(matches!(
        OverheadStamp::parse("2026-11-06T01\0+24:00:00"),
        Some(None)
    ));
    let date = OverheadStamp::parse("2024-02-29").unwrap().unwrap();
    assert_eq!(date.iso, "2024-02-29T00:00:00");
    let aware = OverheadStamp::parse("2024-02-29T00:00:00Z")
        .unwrap()
        .unwrap();
    assert!(date.compare(&aware).is_none());
    assert_eq!(
        SessionNumber::integer(&Value::String("\x1c1".into())),
        Some(None)
    );
}
#[test]
fn unhashable_ids_preserve_prior_counts_but_unsupported_numbers_defer() {
    let text = r#"{"type":"assistant","message":{"id":[1]}}
{"type":"assistant","message":{"id":"m","content":[{"type":"tool_use","id":"first","name":"Read"},{"type":"tool_use","id":{}},{"type":"tool_use","id":"later","name":"Write"}]}}
{"type":"assistant","message":{"id":"m","content":[{"type":"tool_use","id":"second","name":["bad"]}]}}
{"type":"assistant","message":{"id":"m","content":[{"type":"tool_use","id":"second","name":"Read"},{"type":"tool_use","id":"later","name":"Write"}]}}"#;
    let result = OverheadSession::measure("x", text, &[], &[Json::Null, Json::Null]).unwrap();
    assert_eq!(result["row"]["assistant_turns"], 1);
    assert_eq!(result["row"]["tool_calls"], 3);
    assert_eq!(result["row"]["tools"], json!({"Read":1,"Write":1}));
    let text =
        r#"{"type":"assistant","message":{"usage":{"input_tokens":7,"output_tokens":"bad"}}}"#;
    let result = OverheadSession::measure("x", text, &[], &[Json::Null, Json::Null]).unwrap();
    assert_eq!(result["row"]["tok_total"], 7);
    let text = r#"{"type":"assistant","message":{"usage":{"input_tokens":"9223372036854775808"}}}"#;
    assert!(OverheadSession::measure("x", text, &[], &[Json::Null, Json::Null]).is_none());
}

#[test]
fn integer_string_limit_counts_leading_unicode_zeroes_not_signs_or_underscores() {
    assert_eq!(
        SessionNumber::string_with_limit(" +٠_٠_١ ", 3),
        Some(Some(1))
    );
    assert_eq!(SessionNumber::string_with_limit("-0001", 3), Some(None));
    assert_eq!(
        SessionNumber::string_with_limit("０_０_０_１", 3),
        Some(None)
    );
    assert_eq!(
        SessionNumber::string_with_limit(&format!("{}1", "0".repeat(4300)), 4300),
        Some(None)
    );
    assert_eq!(
        SessionNumber::string_with_limit(&format!("{}1", "0".repeat(4300)), 0),
        Some(Some(1))
    );
}

#[test]
fn incomparable_timestamps_skip_only_the_entry_and_keep_first_directory() {
    let rows = [
        json!({"type":"assistant","cwd":"/first","timestamp":"2026-12-01T01:00:00","uuid":"a"}),
        json!({"type":"assistant","timestamp":"2026-12-01T01:00:00Z","uuid":"b"}),
        json!({"type":"assistant","timestamp":"2026-12-01T02:00:00","uuid":"b"}),
        json!({"type":"assistant","timestamp":"bad","uuid":"c"}),
    ];
    let text = rows
        .iter()
        .map(Json::to_string)
        .collect::<Vec<_>>()
        .join("\n");
    for (since, turns) in [(Json::Null, 3), (json!("2026-12-01T00:00:00Z"), 2)] {
        let report = OverheadSession::measure("session", &text, &[], &[since, Json::Null]).unwrap();
        assert_eq!(report["row"]["assistant_turns"], turns);
        assert_eq!(report["row"]["cwd"], "/first");
    }
}
