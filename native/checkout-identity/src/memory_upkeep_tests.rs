use super::*;

#[test]
fn startup_columns_keep_live_zero_and_discard_only_inactive_placeholders() {
    let run = |p: &Value| MemoryUpkeep::evaluate("upkeep-startup-text", p);
    let input = json!({"unicode":MemoryTerms::version(),"statuses":["active","pending","approved"],
        "today":"2026-11-13","render":true,"texts":"WyJTYW1lISIsImRvY3MiXQ",
        "records":{"profiles":[
            {"status":"active","scope":"task","body":0,"source":1,"review":"2026-11-13"},
            {"status":"retired"},
            {"status":"pending","scope":"all","body":0,"source":1,"review":"2099-01-01"}],
            "records":[[0],[1],[2]],"id_bytes":{"slots":"AAECAg",
                "ids":"AAAAAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAABAAAAAAAAAAABAAAAAAAAAAIAAAAAAAAAAA"}}});
    assert_eq!(
        run(&input),
        Some(json!({
            "counts":{"expired":1,"exact_duplicates":1,"shared_source":1,"unfinished":1},
            "text":"Project memory upkeep: expired=1 exact_duplicates=1 shared_source=1 unfinished=1"
        }))
    );
    for (path, bad) in [
        ("/records/id_bytes/slots", json!("AAECAQ")),
        ("/records/records/2/0", json!(3)),
        ("/records/profiles/1/status", json!("active")),
        ("/records/profiles/2/scope", json!("x".repeat(42))),
        ("/records/profiles/2/source", json!(2)),
        ("/records/profiles/0/review", json!("2026-02-29")),
    ] {
        let mut invalid = input.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none());
    }
    let mut extra = input;
    extra["records"]["profiles"]
        .as_array_mut()
        .unwrap()
        .push(json!({"status":"old"}));
    assert!(run(&extra).is_none());
}

#[test]
fn repeated_startup_rows_keep_one_borrowed_profile_and_every_link() {
    // 29,999 zero IDs, then ID 1 replacing zero. A repeated target still
    // contributes once per live row to unfinished work.
    let ids = "A".repeat(29_999 * 12) + "AQAAAAAAAAABAAAAAAAAAAA";
    let packet = json!({"unicode":MemoryTerms::version(),"statuses":["active"],
        "today":"2026-11-13","texts":"WyJTYW1lISIsImRvY3MiXQ",
        "records":{"profiles":[
            {"status":"active","scope":"task","body":0,"source":1,"review":"2026-11-13"}],
            "records":[[0]],"id_bytes":{"runs":[30_000],"ids":ids}}});
    let column = &packet["records"];
    {
        let (rows, profiles) =
            MemoryUpkeep::startup_records(column, &HashSet::from(["active"])).unwrap();
        assert!(std::ptr::eq(&profiles[0], &column["profiles"][0]));
        assert_eq!(rows.len(), 30_000);
        assert!(rows.iter().all(|row| row.as_array().unwrap().len() == 3));
    }
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(json!({"counts":{
            "expired":30_000,"exact_duplicates":1,"shared_source":1,"unfinished":29_999
        }}))
    );
}

#[test]
fn startup_profiles_reject_forward_slots_and_hidden_inactive_identifiers() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"statuses":["active"],
        "today":"2026-11-13","texts":"WyJTYW1lISIsImRvY3MiXQ",
        "records":{"profiles":[
            {"status":"active","scope":"task","body":0,"source":1,"review":"2026-11-13"},
            {"status":"retired"}],
            "records":[[0],[1]],"id_bytes":"AAAAAAAAAAAAAAAAAAAAAAAA"}});
    let run = |p: &Value| MemoryUpkeep::evaluate("upkeep-startup-text", p);
    assert_eq!(run(&packet).unwrap()["counts"]["expired"], 1);
    for invalid in [json!([[1], [0]]), json!([[0], [0]]), json!([[0], [1, 0]])] {
        packet["records"]["records"] = invalid;
        assert!(run(&packet).is_none());
    }
    packet["records"]["records"] = json!([[0], [1]]);
    for inactive in ["AAAAAAAAAAAB", "AQAAAAAAAAAAAAAAAAAAAAA"] {
        packet["records"]["id_bytes"] = json!(format!("AAAAAAAAAAAA{inactive}"));
        assert!(run(&packet).is_none());
    }
}

#[test]
fn live_columns_consume_exactly_the_selected_ids_in_original_order() {
    let run = |p: &Value| MemoryUpkeep::evaluate("upkeep-live", p);
    let columns = json!({"profiles":["active","retired","pending","approved","ACTIVE"],
        "slots":"AAECAwQA","ids":"AAAAAAAAAAMAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAI"});
    let reference = live(
        json!([{"status":"active","id":"0000000000000003"},{"status":"retired"},
        {"status":"pending","id":"0000000000000000"},{"status":"approved","id":"0000000000000000"},
        {"status":"ACTIVE"},{"status":"active","id":"0000000000000002"}]),
    );
    let compact = live(columns);
    assert_eq!(run(&compact), Some(json!({"indices":[2,3,5,0]})));
    assert_eq!(run(&compact), run(&reference));
    assert_eq!(
        run(&live(
            json!({"profiles":["retired"],"slots":"AAA","ids":""})
        )),
        Some(json!({"indices":[]}))
    );
    for (field, bad) in [
        ("slots", json!("AAIDAQQA")),
        ("slots", json!("AAECAwQF")),
        ("slots", json!("AAECAwMA")),
        (
            "profiles",
            json!(["active", "retired", "active", "approved", "ACTIVE"]),
        ),
        (
            "profiles",
            json!(["active", "retired", "pending", "retired2", "ACTIVE"]),
        ),
        ("ids", json!("AAAAAAAAAAA")),
        ("ids", json!("AAA")),
        ("extra", json!(false)),
    ] {
        let mut invalid = compact.clone();
        invalid["records"][field] = bad;
        assert!(run(&invalid).is_none());
    }
}

#[test]
fn replacement_columns_keep_tied_duplicate_targets_and_missing_positions() {
    // 3 -> 0, 0, 1 -> 0, 0 -> 3, 1 -> 0, 4 -> 5 (dangling).
    let column = "AQAAAAAAAAADAAAAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAEAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAADAQAAAAAAAAABAAAAAAAAAAABAAAAAAAAAAQAAAAAAAAABQ";
    let mut input = packet(json!({"id_bytes":column}));
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-replacements", &input),
        Some(json!({"members":[[3],[2,4,0],[],[2,4,0],[],[]],"count":3}))
    );
    assert!(MemoryUpkeep::evaluate("upkeep-live", &input).is_none());
    for bad in [
        json!(""),
        json!("AgAAAAAAAAAA"),
        json!(&column[..column.len() - 2]),
        json!({"by_row":"AAAAAAAAAAA","targets":"AAAC"}),
    ] {
        input["records"]["id_bytes"] = bad;
        assert!(MemoryUpkeep::evaluate("upkeep-replacements", &input).is_none());
    }
    let duplicate = json!({"id":"a","replaces":"a"});
    assert!(MemoryUpkeep::link_results(std::iter::repeat(&duplicate).take(800), true).is_none());
}

#[test]
fn replacement_order_is_stable_for_ties_and_unsorted_input() {
    for (ids, expected) in [(["a", "a", "z"], [1, 2, 3]), (["z", "a", "a"], [2, 3, 1])] {
        let mut rows = vec![json!({"id":"old"})];
        rows.extend(ids.into_iter().map(|id| json!({"id":id,"replaces":"old"})));
        assert_eq!(
            MemoryUpkeep::linked_rows(rows.iter()),
            Some(json!([{"index":0,"replacements":expected}]))
        );
        rows[2]["replaces"] = json!(false);
        assert!(MemoryUpkeep::linked_rows(rows.iter()).is_none());
    }
}

#[test]
fn duplicate_scope_counts_match_frequency_reference_for_every_prefix() {
    for mut code in 0..4096 {
        let mut state = None;
        let mut counts = HashMap::new();
        for length in 1..=6 {
            let scope = ["all", "task", "analysis", "other"][code % 4];
            code /= 4;
            *counts.entry(scope).or_insert(0) += 1;
            let expected = if counts.contains_key("all") {
                usize::from(length > 1)
            } else {
                counts.values().filter(|&&n| n > 1).count()
            };
            let entry = state.get_or_insert(BodyScopes::Single(scope, false));
            if length > 1 {
                entry.observe(scope);
            }
            assert_eq!(entry.count(), expected);
        }
    }
}

#[test]
fn global_scope_does_not_hide_invalid_later_rows() {
    let mut packet = startup_selection();
    let mut bad = packet["records"][0].clone();
    bad["scope"] = Value::Null;
    packet["records"].as_array_mut().unwrap().push(bad);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
}

fn startup_selection() -> Value {
    json!({"unicode":MemoryTerms::version(),"today":"2026-11-13",
    "statuses":["active","pending","approved"],"records":[
        {"id":"a","status":"active","scope":"task","body":"Same!","source":"Docs",
         "replaces":null,"review":"2026-11-13"},
        {"id":"b","status":"pending","scope":"all","body":" same ","source":"docs!",
         "replaces":"a","review":"2099-01-01"},
        {"id":"c","status":"retired","scope":null,"body":[],"source":false,
         "replaces":"b","review":"bad date"},
        {"id":null,"status":"ACTIVE","scope":null,"body":null,"source":null,
         "replaces":null,"review":null}
    ]})
}

#[test]
fn startup_text_slots_keep_normalization_selection_and_rendering() {
    let mut packet = startup_selection();
    packet["render"] = json!(true);
    let expected = MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap();
    // UTF-8 JSON for ["Same!","Docs"," same ","docs!"].
    packet["texts"] = json!("WyJTYW1lISIsIkRvY3MiLCIgc2FtZSAiLCJkb2NzISJd");
    for i in 0..2 {
        packet["records"][i]["body"] = json!(2 * i);
        packet["records"][i]["source"] = json!(2 * i + 1);
    }
    packet["records"][2] = json!({"status":"retired"});
    packet["records"][3] = json!({"status":"ACTIVE"});
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(expected)
    );
    assert!(MemoryUpkeep::evaluate("upkeep-startup-dates", &packet).is_none());
    for value in [
        json!("!"),
        json!(false),
        json!("W10"),
        json!("WyJhIiwiYSJd"),
    ] {
        let mut bad = packet.clone();
        bad["texts"] = value;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &bad).is_none());
    }
    for value in [json!(1), json!(4), json!("3"), json!(true)] {
        let mut bad = packet.clone();
        bad["records"][1]["source"] = value;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &bad).is_none());
    }
    packet["records"][0]["body"] = json!(1);
    packet["records"][0]["source"] = json!(0);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
}

#[test]
fn startup_notice_matches_captured_count_order_and_preserves_legacy_shape() {
    let mut packet = startup_selection();
    let legacy = MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap();
    assert_eq!(legacy.as_object().unwrap().len(), 1);
    packet["render"] = json!(true);
    let result = MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap();
    assert_eq!(result["counts"], legacy["counts"]);
    assert_eq!(
        result["text"],
        json!("Project memory upkeep: expired=1 exact_duplicates=1 shared_source=1 unfinished=1")
    );
    assert_eq!(result.as_object().unwrap().len(), 2);
}

#[test]
fn startup_notice_empty_and_inactive_counts_stay_silent() {
    let mut packet = startup_selection();
    packet["render"] = json!(true);
    for records in [
        json!([]),
        json!([{"id":null,"status":"retired","body":null,
        "scope":null,"source":null,"review":null,"replaces":null}]),
    ] {
        packet["records"] = records;
        assert_eq!(
            MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap()["text"],
            json!("")
        );
    }
}

#[test]
fn startup_notice_renders_multidigit_counts_and_keeps_zero_fields() {
    let mut packet = startup_selection();
    packet["render"] = json!(true);
    packet["records"] = json!((0..12)
        .map(|id| json!({"id":id.to_string(),"status":"active",
        "body":"Same!","source":"Docs","scope":"task","review":"2026-11-13","replaces":null}))
        .collect::<Vec<_>>());
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap()["text"],
        json!("Project memory upkeep: expired=12 exact_duplicates=1 shared_source=1 unfinished=0")
    );
}

#[test]
fn startup_notice_requires_literal_true_and_closed_text_mode_schema() {
    for flag in [json!(false), json!(null), json!(1), json!("true")] {
        let mut packet = startup_selection();
        packet["render"] = flag;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
    }
    let mut packet = startup_selection();
    packet["render"] = json!(true);
    for operation in [
        "upkeep-live",
        "upkeep-replacements",
        "upkeep-startup",
        "upkeep-startup-dates",
    ] {
        assert!(MemoryUpkeep::evaluate(operation, &packet).is_none());
    }
    packet["extra"] = json!(true);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
    packet.as_object_mut().unwrap().remove("extra");
    packet["records"][0]["review"] = json!("1900-02-29");
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
}

#[test]
fn startup_selects_exact_statuses_before_parsing_ignored_values() {
    let mut packet = startup_selection();
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(json!({"counts":{
        "expired":1,"exact_duplicates":1,"shared_source":1,"unfinished":1}}))
    );
    packet["statuses"] = json!(["pending"]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(json!({"counts":{
        "expired":0,"exact_duplicates":0,"shared_source":0,"unfinished":0}}))
    );
    packet["statuses"] = json!([]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(json!({"counts":{
        "expired":0,"exact_duplicates":0,"shared_source":0,"unfinished":0}}))
    );
}

#[test]
fn startup_selection_has_closed_schema_and_is_exclusive_to_text_mode() {
    let packet = startup_selection();
    for operation in ["upkeep-startup", "upkeep-startup-dates"] {
        assert!(MemoryUpkeep::evaluate(operation, &packet).is_none());
    }
    for statuses in [json!(null), json!(true), json!(["active", 1])] {
        let mut invalid = packet.clone();
        invalid["statuses"] = statuses;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &invalid).is_none());
    }
    let mut invalid = packet.clone();
    invalid["extra"] = json!(true);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &invalid).is_none());
    for value in [json!(true), json!(null), json!(3)] {
        let mut invalid = packet.clone();
        invalid["records"][2]["status"] = value;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &invalid).is_none());
    }
    let mut invalid = packet;
    invalid["records"][2]
        .as_object_mut()
        .unwrap()
        .remove("body");
    invalid["records"][2]["other"] = json!(null);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &invalid).is_none());
}

#[test]
fn startup_selection_declines_invalid_selected_rows_without_partial_counts() {
    for (key, value) in [
        ("body", json!(null)),
        ("review", json!("bad date")),
        ("replaces", json!([])),
        ("id", json!(false)),
    ] {
        let mut packet = startup_selection();
        packet["records"][1][key] = value;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
    }
}

fn packet(records: Value) -> Value {
    json!({"unicode":MemoryTerms::version(),"records":records})
}

fn live(records: Value) -> Value {
    let mut value = packet(records);
    value["statuses"] = json!(["active", "pending", "approved"]);
    value
}

fn startup(records: Value, today: i64) -> Value {
    let mut value = packet(records);
    value["today"] = json!(today);
    value
}

fn row(id: &str, scope: &str, body: &str, source: &str, replaces: Value, review: i64) -> Value {
    json!({"id":id,"scope":scope,"body":body,"source":source,"replaces":replaces,"review":review})
}

#[test]
fn live_selection_preserves_status_case_unicode_order_and_duplicate_ties() {
    let value = live(json!([
        {"id":"𐀀","status":"active"},{"id":"a","status":"pending"},
        {"id":"a","status":"approved"},{"id":"0","status":"retired"},
        {"id":"\u{e000}","status":"active"},{"id":"0","status":"ACTIVE"}
    ]));
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-live", &value),
        Some(json!({"indices":[1,2,4,0]}))
    );
    let mut custom = value.clone();
    custom["statuses"] = json!(["retired"]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-live", &custom),
        Some(json!({"indices":[3]}))
    );
}

#[test]
fn replacement_findings_keep_input_order_duplicate_targets_and_sorted_duplicates() {
    let value = packet(json!([
        {"id":"b","replaces":"a"},{"id":"a","replaces":null},
        {"id":"c","replaces":"a"},{"id":"a","replaces":"b"},
        {"id":"c","replaces":"a"},{"id":"orphan","replaces":"absent"}
    ]));
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-replacements", &value),
        Some(json!({"findings":[
            {"index":0,"replacements":[3]},{"index":1,"replacements":[0,2,4]},
            {"index":3,"replacements":[0,2,4]}
        ]}))
    );
    let empty = packet(json!([{"id":"","replaces":""},{"id":"a","replaces":null}]));
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-replacements", &empty),
        Some(json!({"findings":[]}))
    );
}

#[test]
fn startup_counts_scope_bridges_and_disjoint_groups_without_fuzzy_comparison() {
    let records = json!([
        row("a", "task", "same", "docs", Value::Null, 10),
        row("b", "task", "same", "docs", json!("a"), 11),
        row("c", "review", "same", "other", Value::Null, 9),
        row("d", "review", "same", "different", Value::Null, 30)
    ]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup", &startup(records.clone(), 10)),
        Some(json!({"counts":{"expired":2,"exact_duplicates":2,"shared_source":1,"unfinished":1}}))
    );
    let mut bridged = records;
    bridged[3]["scope"] = json!("all");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup", &startup(bridged, 10)),
        Some(json!({"counts":{"expired":2,"exact_duplicates":1,"shared_source":1,"unfinished":1}}))
    );
}

#[test]
fn startup_empty_bodies_and_empty_references_follow_distinct_original_rules() {
    let records = json!([
        row("", "all", "", "", json!(""), 1),
        row("a", "all", "", "", Value::Null, 3652059),
        row("a", "task", "x", "source", json!("a"), 2)
    ]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup", &startup(records, 2)),
        Some(json!({"counts":{"expired":2,"exact_duplicates":0,"shared_source":1,"unfinished":3}}))
    );
}

#[test]
fn pure_payloads_preserve_exact_strings_and_do_not_normalize_them() {
    let records = json!([
        row("a", "task", "A", "Docs!", Value::Null, 100),
        row("b", "task", "a", "docs", Value::Null, 100)
    ]);
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup", &startup(records, 99)),
        Some(json!({"counts":{"expired":0,"exact_duplicates":0,"shared_source":0,"unfinished":0}}))
    );
}

#[test]
fn all_operations_accept_valid_empty_payloads() {
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-live", &live(json!([]))),
        Some(json!({"indices":[]}))
    );
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-replacements", &packet(json!([]))),
        Some(json!({"findings":[]}))
    );
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup", &startup(json!([]), 1)),
        Some(json!({"counts":{"expired":0,"exact_duplicates":0,"shared_source":0,"unfinished":0}}))
    );
}

#[test]
fn protocol_rejects_wrong_version_extra_fields_and_invalid_ordinals() {
    for operation in [
        "upkeep-live",
        "upkeep-replacements",
        "upkeep-startup",
        "upkeep-startup-dates",
    ] {
        assert!(MemoryUpkeep::evaluate(operation, &json!([])).is_none());
        let mut wrong = packet(json!([]));
        wrong["unicode"] = json!("wrong");
        assert!(MemoryUpkeep::evaluate(operation, &wrong).is_none());
    }
    assert!(MemoryUpkeep::evaluate("unknown", &packet(json!([]))).is_none());
    let mut extra = startup(json!([]), 1);
    extra["extra"] = json!(true);
    assert!(MemoryUpkeep::evaluate("upkeep-startup", &extra).is_none());
    for invalid in [
        json!(0),
        json!(-1),
        json!(3652060),
        json!(true),
        json!(1.0),
        json!(null),
    ] {
        let mut value = startup(json!([]), 1);
        value["today"] = invalid.clone();
        assert!(MemoryUpkeep::evaluate("upkeep-startup", &value).is_none());
        let mut item = row("a", "task", "body", "source", Value::Null, 1);
        item["review"] = invalid;
        assert!(MemoryUpkeep::evaluate("upkeep-startup", &startup(json!([item]), 1)).is_none());
    }
    let mut bad_status = live(json!([]));
    bad_status["statuses"] = json!([1]);
    assert!(MemoryUpkeep::evaluate("upkeep-live", &bad_status).is_none());
}

#[test]
fn startup_iso_dates_preserve_boundaries_and_count_each_duplicate_id_independently() {
    let mut records = json!([
        row("a", "task", "same", "docs", Value::Null, 1),
        row("a", "all", "same", "docs", json!("a"), 1),
        row("c", "review", "", "other", Value::Null, 1)
    ]);
    for (index, text) in ["2000-02-29", "2000-03-01", "0001-01-01"]
        .iter()
        .enumerate()
    {
        records[index]["review"] = json!(text);
    }
    let mut value = packet(records);
    value["today"] = json!("2000-02-29");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-dates", &value),
        Some(json!({"counts":{"expired":2,"exact_duplicates":1,"shared_source":1,"unfinished":2}}))
    );
    value["today"] = json!("0001-01-01");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-dates", &value).unwrap()["counts"]["expired"],
        json!(1)
    );
    value["today"] = json!("9999-12-31");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-dates", &value).unwrap()["counts"]["expired"],
        json!(3)
    );
}

#[test]
fn startup_iso_dates_reject_malformed_calendar_and_cross_schema_values_atomically() {
    let mut value = packet(json!([
        {"id":"a","scope":"task","body":"x","source":"docs","replaces":null,"review":"2026-11-13"},
        {"id":"b","scope":"task","body":"x","source":"docs","replaces":null,"review":"2026-11-13"}
    ]));
    value["today"] = json!("2026-11-13");
    for bad in [
        json!("1900-02-29"),
        json!("0000-01-01"),
        json!("10000-01-01"),
        json!("2026-13-01"),
        json!("20261113"),
        json!("2026-W46-5"),
        json!("２０２６-11-13"),
        json!("2026-11-13\n"),
        json!(739933),
        json!(true),
        json!(null),
    ] {
        let mut row = value.clone();
        row["records"][1]["review"] = bad.clone();
        assert!(MemoryUpkeep::evaluate("upkeep-startup-dates", &row).is_none());
        row = value.clone();
        row["today"] = bad;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-dates", &row).is_none());
    }
    assert!(MemoryUpkeep::evaluate("upkeep-startup", &value).is_none());
    value["extra"] = json!(true);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-dates", &value).is_none());
}

#[test]
fn startup_iso_dates_empty_payload_still_validates_today() {
    let mut value = packet(json!([]));
    value["today"] = json!("9999-12-31");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-dates", &value),
        Some(json!({"counts":{"expired":0,"exact_duplicates":0,"shared_source":0,"unfinished":0}}))
    );
    value["today"] = json!("2026-02-30");
    assert!(MemoryUpkeep::evaluate("upkeep-startup-dates", &value).is_none());
}

#[test]
fn startup_raw_text_normalizes_body_and_source_in_the_existing_count_pass() {
    let mut value = packet(json!([
        {"id":"a","scope":"task","body":" ΟΣ! ","source":"Docs!","replaces":null,"review":"2026-11-13"},
        {"id":"b","scope":"all","body":"ος","source":" docs ","replaces":"a","review":"2099-01-01"},
        {"id":"c","scope":"review","body":" !!! ","source":"!?","replaces":null,"review":"2026-11-12"}
    ]));
    value["today"] = json!("2026-11-13");
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &value),
        Some(json!({"counts":{"expired":2,"exact_duplicates":1,"shared_source":1,"unfinished":1}}))
    );
    let legacy = MemoryUpkeep::evaluate("upkeep-startup-dates", &value).unwrap();
    assert_eq!(legacy["counts"]["exact_duplicates"], json!(0));
    value["records"][2]["review"] = json!("2026-02-30");
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &value).is_none());
}

#[test]
fn malformed_later_rows_decline_without_returning_a_partial_prefix() {
    for bad in [
        json!({"id":"a"}),
        json!({"id":1,"status":"active"}),
        json!({"id":"a","status":"active","extra":1}),
    ] {
        assert!(MemoryUpkeep::evaluate(
            "upkeep-live",
            &live(json!([
                {"id":"a","status":"active"},bad
            ]))
        )
        .is_none());
    }
    for link in [json!(false), json!(1), json!([]), json!({})] {
        assert!(MemoryUpkeep::evaluate(
            "upkeep-replacements",
            &packet(json!([
                {"id":"a","replaces":null},{"id":"b","replaces":link}
            ]))
        )
        .is_none());
    }
    let mut bad = row("a", "task", "body", "source", Value::Null, 1);
    bad["body"] = json!(null);
    assert!(MemoryUpkeep::evaluate("upkeep-startup", &startup(json!([bad]), 1)).is_none());
}

#[test]
fn sparse_inactive_summary_rows_require_a_non_selected_status() {
    let mut packet = startup_selection();
    let expected = MemoryUpkeep::evaluate("upkeep-startup-text", &packet).unwrap();
    packet["records"][2] = json!({"status":"retired"});
    packet["records"][3] = json!({"status":"ACTIVE"});
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-startup-text", &packet),
        Some(expected)
    );
    for invalid in [
        json!({"status":"active"}),
        json!({"status":false}),
        json!({"status":"retired","body":null}),
    ] {
        packet["records"][2] = invalid;
        assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
    }
    packet["records"][2] = json!({"status":"retired"});
    packet["statuses"] = json!(["retired"]);
    assert!(MemoryUpkeep::evaluate("upkeep-startup-text", &packet).is_none());
}

#[test]
fn status_only_selection_requires_inactive_status() {
    let mut packet = live(json!([{"status":"retired"},{"status":"active","id":"a"}]));
    assert_eq!(
        MemoryUpkeep::evaluate("upkeep-live", &packet),
        Some(json!({"indices":[1]}))
    );
    packet["statuses"] = json!(["retired"]);
    assert!(MemoryUpkeep::evaluate("upkeep-live", &packet).is_none());
}
