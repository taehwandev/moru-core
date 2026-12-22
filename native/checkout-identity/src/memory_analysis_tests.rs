use super::*;
use crate::memory_json::PROJECTION_BYTES;

#[test]
fn chunked_shortlist_charges_original_escapes_and_keeps_positions() {
    let mut packet = fused_request(json!([
        [[0, 1], 0, null, 0],
        [[2], 0, null, 0],
        [[0, 1], 0, null, 1],
        [[], 0, null, 0],
        [[3], 1, [2], 2]
    ]));
    packet["id_chunks"] = json!(["😀\"\\\n", "한", "a", "old"]);
    packet["profiles"] = json!([
        ["active", "analysis", "2099-01-01"],
        ["retired", "analysis", "2099-01-01"]
    ]);
    packet["binding"] = json!({"question":0,"context":1});
    for key in ["sparse", "packed", "binding_codes", "output", "widths"] {
        packet[key] = json!(true);
    }
    packet["details"] = json!([
        [[0, 1], null, null, 3, null, null, null],
        [[0, 1], null, null, 5, null, null, null],
        [null, null, null, null, null, null, null]
    ]);
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    let id = "😀\"\\\n한";
    let expected = json!([{"id":"","body":"x"},{"id":id,"body":"x"},{"id":id,"body":"xyz"}]);
    let rows = MemoryAnalysis::project_rows(expected.as_array().unwrap().iter()).unwrap();
    let plans = MemoryAnalysis::plans(&rows).unwrap();
    assert_eq!(run(&packet), Some(json!({"indices":[3,0,2],"plans":plans})));
    for (path, bad) in [
        ("/details/0/1", json!(2)),
        ("/records/4/2", json!([4])),
        ("/records/1/0", json!(false)),
        ("/records/2/3", json!(2)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet["id_bytes"] = json!("");
    assert!(run(&packet).is_none());
}

#[test]
fn dense_shortlist_keeps_equal_ids_with_distinct_costs_and_checks_hidden_slots() {
    // 15 replaces 0, the second 15 is a stable tie, retired 4 replaces 7.
    let mut packet = fused_request(json!([[0, 0], [0, 0], [0, 1], [0, 0], [1, 2]]));
    packet["id_bytes"] =
        json!("AAAAAAAAAAAAAQAAAAAAAAAPAAAAAAAAAAAAAAAAAAAAAA8AAAAAAAAAAAcBAAAAAAAAAAQAAAAAAAAABw");
    packet["profiles"] = json!([
        ["active", "analysis", "2099-01-01"],
        ["retired", "analysis", "2099-01-01"]
    ]);
    packet["binding"] = json!({"question":0,"context":1});
    for key in ["sparse", "packed", "binding_codes"] {
        packet[key] = json!(true);
    }
    packet["details"] = json!([[[0, 1]], [[0, 1]], [null]]);
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    assert_eq!(run(&packet), Some(json!({"indices":[1,2]})));
    packet["output"] = json!(true);
    packet["widths"] = json!(true);
    packet["details"] = json!([
        [[0, 1], null, null, 3, null, null, null],
        [[0, 1], null, null, 5, null, null, null],
        [null, null, null, null, null, null, null]
    ]);
    let id = "000000000000000f";
    let expected = json!([{"id":id,"body":"x"},{"id":id,"body":"xyz"}]);
    let rows = MemoryAnalysis::project_rows(expected.as_array().unwrap().iter()).unwrap();
    let plans = MemoryAnalysis::plans(&rows).unwrap();
    assert_eq!(run(&packet), Some(json!({"indices":[1,2],"plans":plans})));
    let mut shared = packet.clone();
    shared["records"] = json!([[0, 0], [0, 1], [0, 0], [1, 2]]);
    shared["id_bytes"] = json!({"ids":packet["id_bytes"], "runs":[2,1,1,1]});
    assert_eq!(run(&shared), run(&packet));
    shared["records"][3][1] = json!(3);
    assert!(run(&shared).is_none());
    for (path, bad) in [
        ("/records/0/1", json!(true)),
        ("/records/4/1", json!(3)),
        ("/records/4/1", json!(0)),
        ("/details/0/1", json!(18)),
        ("/details/1/3", json!(1)),
        ("/details/2/0", json!(["0", 1])),
        ("/id_bytes", json!("AAAA")),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    for key in ["details", "id_bytes", "profiles"] {
        let mut invalid = packet.clone();
        invalid.as_object_mut().unwrap().remove(key);
        assert!(run(&invalid).is_none(), "{key}");
    }
}

#[test]
fn profiled_shortlist_ranks_raw_ids_and_charges_their_quoted_width() {
    let id = "한\"😀";
    let mut packet = fused_request(json!([
        [id, 0, null, [0, 1]],
        ["a", 0, null, [0, 1]],
        [id, 0, null, [0, 1]],
        ["b", 0, null, [0, 1]],
        ["old", 1, "a", null]
    ]));
    packet["profiles"] = json!([
        ["active", "analysis", "2099-01-01"],
        ["retired", "all", "2099-01-01"]
    ]);
    packet["binding"] = json!({"question":0,"context":1});
    for key in ["sparse", "packed", "binding_codes"] {
        packet[key] = json!(true);
    }
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    assert_eq!(run(&packet), Some(json!({"indices":[3,0,2]})));
    packet["output"] = json!(true);
    packet["widths"] = json!(true);
    for row in packet["records"].as_array_mut().unwrap() {
        row.as_array_mut().unwrap().extend(vec![Value::Null; 6]);
    }
    let expected = json!([{"id":"b"},{"id":id},{"id":id}]);
    let rows = MemoryAnalysis::project_rows(expected.as_array().unwrap().iter()).unwrap();
    let plans = MemoryAnalysis::plans(&rows).unwrap();
    assert_eq!(run(&packet), Some(json!({"indices":[3,0,2],"plans":plans})));
    for (path, bad) in [
        ("/records/1/1", json!(false)),
        ("/records/4/1", json!(2)),
        ("/records/2/4", json!(1)),
        ("/profiles/1/2", json!("2099-02-29")),
        ("/profiles/0/1", json!("")),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
}

#[test]
fn packed_shortlist_retains_non_analysis_edges_and_original_output_widths() {
    let row = json!([
        "2",
        "active",
        "analysis",
        "2099-01-01",
        null,
        [0, 1],
        3,
        null,
        12,
        9,
        null,
        null
    ]);
    let mut packet = fused_request(json!([row, row, row, row]));
    packet["records"][1][0] = json!("1");
    packet["records"][2][0] = json!("0");
    packet["records"][2][5] = json!([1, 0]);
    packet["records"][3] = json!([
        "3",
        "retired",
        "analysis",
        "2099-01-01",
        "1",
        null,
        3,
        null,
        null,
        null,
        null,
        null
    ]);
    packet["binding"] = json!({"question":0,"context":1});
    for key in ["sparse", "packed", "widths", "binding_codes", "output"] {
        packet[key] = json!(true);
    }
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    let rows = MemoryAnalysis::project_rows([&fused_row("z")].into_iter()).unwrap();
    let plan = json!([rows[0]["size"], ["id", "body", "source"]]);
    assert_eq!(run(&packet), Some(json!({"indices":[0],"plans":[plan]})));
    assert!(MemoryAnalysis::selection(&packet).is_none());
    for (path, bad) in [
        ("/records/0/6", json!(false)),
        ("/records/0/8", json!(1)),
        ("/records/2/5", json!([null, "0"])),
        ("/records/3/4", json!(0)),
        ("/records/1", json!([])),
        ("/packed", json!(false)),
        ("/binding_codes", json!(false)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    let output = json!({"unicode":MemoryTerms::version(),"widths":true,"packed":true,
        "records":[["2",3,null,12,9,null,null]]});
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-output", &output),
        Some(json!({"plans":[plan]}))
    );
    packet.as_object_mut().unwrap().remove("widths");
    packet.as_object_mut().unwrap().remove("output");
    for row in packet["records"].as_array_mut().unwrap() {
        row.as_array_mut().unwrap().truncate(6);
    }
    assert_eq!(run(&packet), Some(json!({"indices":[0]})));
}

#[test]
fn shared_analysis_columns_match_original_positions_and_combine_equal_costs() {
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-candidates", p);
    let mut input = json!({"unicode":MemoryTerms::version(),"scope":0,
        "sparse":true,"binding_codes":true,"candidate_columns":true,
        "binding":{"question":0,"context":null},
        "records":[[0,0,null],[0],[null,null],[1,null],[0,1,null]],
        "column_order":[0,1,2,3,4,0,3,0]});
    assert_eq!(run(&input), Some(json!({"indices":[0,5,7]})));
    input["records"][3][0] = json!(0);
    assert!(run(&input).is_none());
    let presence = json!({"unicode":MemoryTerms::version(),"scope":0,
        "sparse":true,"presence":true,"candidate_columns":true,"binding":{},
        "records":[[0,true],[0],[null,true],[1,true]],"column_order":[0,1,2,3,0,0]});
    assert_eq!(run(&presence), Some(json!({"indices":[0,4,5]})));

    let project = |p: &Value| MemoryAnalysis::evaluate("analysis-output", p);
    let mut output = json!({"unicode":MemoryTerms::version(),"widths":true,"columns":true,
        "records":[[3,null,4,null,null,null],[4,null,3,null,null,null],[null,null,null,4,null,null]],
        "column_order":[0,1,2,0,2,1]});
    let rows = [
        json!({"id":"a","body":"xy"}),
        json!({"id":"한한","body":"😀"}),
        json!({"source":"\""}),
    ];
    let expected = MemoryAnalysis::project_rows(rows.iter()).unwrap();
    assert_eq!(
        project(&output),
        Some(json!({"plans":{
        "layouts":[["id","body"],["source"]],
        "rows":[[expected[0]["size"],0],[expected[2]["size"],1]],
        "order":[0,0,1,0,1,0]}}))
    );
    for bad in [
        json!(null),
        json!([0, 1, 2]),
        json!([0, 2, 1, 0, 3]),
        json!([0, 1, 0, 0, 1]),
        json!([0, 1, 2, 3, 4]),
        json!([0, 1, 2, 3, false]),
        json!([0, 1, 2, 3, -1]),
    ] {
        let mut invalid = presence.clone();
        invalid["column_order"] = bad.clone();
        assert!(run(&invalid).is_none());
        output["column_order"] = bad;
        assert!(project(&output).is_none());
    }
}

#[test]
fn candidate_columns_preserve_scope_nulls_and_opaque_short_circuiting() {
    let input = json!({"unicode":MemoryTerms::version(),"scope":0,
        "sparse":true,"binding_codes":true,"candidate_columns":true,
        "binding":{"context":null},
        "records":[[1,null],[0,1,null],[0],[null,null],[0,null,1],[0,null,null]]});
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-candidates", p);
    assert_eq!(run(&input), Some(json!({"indices":[1,5]})));
    assert!(MemoryAnalysis::evaluate("analysis-recall", &input).is_none());
    for (path, bad) in [
        ("/scope", json!("0")),
        ("/scope", Value::Null),
        ("/candidate_columns", json!(false)),
        ("/binding_codes", json!(false)),
        ("/records/0", json!([0, null])),
        ("/records/0", json!([1, true])),
        ("/records/2", json!([])),
        ("/records/3/0", json!(false)),
        ("/records/5", json!([0, null, null, null])),
        ("/records/5/1", json!("1")),
    ] {
        let mut invalid = input.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    let mut presence = json!({"unicode":MemoryTerms::version(),"scope":0,
        "sparse":true,"presence":true,"candidate_columns":true,"binding":{},
        "records":[[0],[1,true],[0,true],[null,true]]});
    assert_eq!(run(&presence), Some(json!({"indices":[2]})));
    presence["records"][1] = json!([1, null]);
    assert!(run(&presence).is_none());
}

#[test]
fn binding_symbols_match_both_columns_only_in_preloaded_requests() {
    let mut input = fused_request(json!([fused_row("z"), fused_row("b"), fused_row("a")]));
    input["sparse"] = json!(true);
    input["binding_codes"] = json!(true);
    input["binding"] = json!({"question":0,"context":1});
    input["records"][0]["analysis"] = input["binding"].clone();
    input["records"][1]["analysis"] = json!({"question":1,"context":0});
    input["records"][2]["analysis"] = input["binding"].clone();
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    assert_eq!(run(&input), Some(json!({"indices":[2,0]})));
    assert!(MemoryAnalysis::selection(&input).is_none());
    for (path, bad) in [
        ("/binding_codes", json!(false)),
        ("/binding/question", json!(null)),
        ("/binding/context", json!("1")),
        ("/records/1/analysis/question", json!(-1)),
        ("/records/0/analysis/context", json!(true)),
    ] {
        let mut invalid = input.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    let mut partial = json!({"unicode":MemoryTerms::version(),"scope":"analysis",
        "sparse":true,"binding_codes":true,"binding":{"context":null},
        "records":[{"scope":"analysis","analysis":{"question":0}},
                   {"scope":"analysis","analysis":{"context":null}},
                   {"scope":"analysis","analysis":{"context":0}}]});
    let filter = |p: &Value| MemoryAnalysis::evaluate("analysis-candidates", p);
    assert_eq!(filter(&partial), Some(json!({"indices":[0,1]})));
    partial["binding"]["context"] = json!(0);
    assert_eq!(filter(&partial), Some(json!({"indices":[2]})));
    partial["records"][0]["analysis"]["question"] = json!("0");
    assert!(filter(&partial).is_none());
}

#[test]
fn compact_ids_rank_by_code_and_charge_original_quoted_width() {
    let mut original = fused_row("한😀\n\"");
    let rows = MemoryAnalysis::project_rows([&original].into_iter()).unwrap();
    let plan = json!([rows[0]["size"], ["id", "body", "source"]]);
    original["id"] = json!("02");
    original["id_width"] = json!(8);
    original["source"] = json!(9);
    original["body"] = json!(12);
    let mut request = fused_request(json!([original, original, original, original]));
    request["sparse"] = json!(true);
    request["output"] = json!(true);
    request["widths"] = json!(true);
    request["records"][1]["id"] = json!("01");
    request["records"][3]["id"] = json!("03");
    request["records"][3]["replaces"] = json!("03");
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-recall", p);
    assert_eq!(
        run(&request),
        Some(json!({"indices":[1,0,2], "plans":[plan,plan,plan]}))
    );
    let mut output = json!({"unicode":MemoryTerms::version(), "widths":true, "records":[original]});
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-output", &output),
        Some(json!({"plans":[plan]}))
    );
    for bad in [
        json!(1),
        json!(false),
        json!("8"),
        Value::Null,
        json!(u64::MAX),
    ] {
        output["records"][0]["id_width"] = bad.clone();
        request["records"][2]["id_width"] = bad;
        assert!(run(&request).is_none());
        assert!(MemoryAnalysis::evaluate("analysis-output", &output).is_none());
    }
}

#[test]
fn width_plans_keep_exact_cost_after_eligibility_and_identity_selection() {
    let mut row = fused_row("a\n");
    row["body"] = json!("한😀\u{0}");
    row["not_when"] = json!("\\");
    let expected = MemoryAnalysis::project_rows([&row].into_iter()).unwrap();
    let plan = json!([expected[0]["size"], ["id", "body", "source", "not_when"]]);
    row["body"] = json!(10);
    row["source"] = json!(9);
    row["not_when"] = json!(4);
    let mut request = fused_request(json!([row, row, row]));
    request["sparse"] = json!(true);
    request["output"] = json!(true);
    request["widths"] = json!(true);
    request["records"][0]["analysis"]["question"] = json!("q");
    request["records"][1]["status"] = json!("retired");
    let run = |input: &Value| MemoryAnalysis::evaluate("analysis-recall", input);
    assert_eq!(run(&request), Some(json!({"indices":[2], "plans":[plan]})));
    assert!(MemoryAnalysis::selection(&request).is_none());
    for key in ["sparse", "output", "widths"] {
        let mut bad = request.clone();
        bad[key] = json!(false);
        assert!(run(&bad).is_none());
    }
    let mut output = json!({"unicode":MemoryTerms::version(), "widths":true, "records":[row]});
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-output", &output),
        Some(json!({"plans":[plan]}))
    );
    for bad in [
        json!(1),
        json!(-1),
        json!(false),
        json!("10"),
        json!(u64::MAX),
    ] {
        output["records"][0]["body"] = bad;
        assert!(MemoryAnalysis::evaluate("analysis-output", &output).is_none());
    }
}

#[test]
fn borrowed_projection_matches_the_output_packet_without_consuming_evidence() {
    let mut records = vec![fused_row("a"), fused_row("b"), fused_row("c")];
    records[0]["body"] = json!("한글😀\n");
    let packet = json!({"unicode":MemoryTerms::version(), "records":records});
    let output = MemoryAnalysis::evaluate("analysis-output", &packet).unwrap();
    let rows = MemoryAnalysis::project_rows(records.iter()).unwrap();
    assert_eq!(rows, output["rows"]);
    assert_eq!(rows[0]["item"]["body"], "한글😀\n");
    assert_eq!(records[0]["analysis"]["question"], "Q");
    records[1]["body"] = json!(false);
    assert!(MemoryAnalysis::project_rows(records.iter()).is_none());
}

#[test]
fn projected_bytes_include_utf8_and_escapes_at_the_envelope_boundary() {
    let mut packet = json!({"indices":[7],"rows":["한😀\n\u{0}\\\"", ""]});
    let overhead = serde_json::to_vec(&packet).unwrap().len();
    for extra in [0, 1] {
        packet["rows"][1] = json!("x".repeat(PROJECTION_BYTES - overhead + extra));
        assert_eq!(
            serde_json::to_vec(&packet).unwrap().len(),
            PROJECTION_BYTES + extra
        );
        MemoryAnalysis::bound_projection(&mut packet).unwrap();
        assert_eq!(packet.get("rows").is_some(), extra == 0);
        assert_eq!(packet["indices"], json!([7]));
    }
}

#[test]
fn compact_analysis_reuses_ordered_fields_for_store_indices_and_output_only() {
    let mut row = fused_row("a");
    row["body"] = json!("한😀".repeat(200));
    row["not_when"] = json!("except");
    let one = MemoryAnalysis::project_rows([&row].into_iter()).unwrap();
    let plan = json!([one[0]["size"], ["id", "body", "source", "not_when"]]);
    let mut packet = json!({"items":[row],"rows":one});
    packet["items"][0]["metadata"] = json!("x".repeat(PROJECTION_BYTES - 2100));
    assert!(!MemoryJson::projection_fits(&packet));
    MemoryAnalysis::bound_projection(&mut packet).unwrap();
    assert!(MemoryJson::projection_fits(&packet));
    assert_eq!(packet["plans"], json!([plan]));
    assert_eq!(packet["items"][0]["body"], row["body"]);
    assert!(packet.get("rows").is_none());

    let mut request = fused_request(json!(vec![row; 750]));
    request["output"] = json!(true);
    let selected = MemoryAnalysis::evaluate("analysis-recall", &request).unwrap();
    let output = json!({"unicode":MemoryTerms::version(), "records":request["records"]});
    let projected = MemoryAnalysis::evaluate("analysis-output", &output).unwrap();
    assert_eq!(selected["plans"], json!(vec![plan; 750]));
    assert_eq!(projected["plans"], selected["plans"]);
    assert_eq!(selected["indices"].as_array().unwrap().len(), 750);
}

#[test]
fn binary_columns_preserve_missing_fields_and_big_endian_costs() {
    let input = json!({"unicode":MemoryTerms::version(), "widths":true, "columns":true,
        "column_bytes":[1,1,2,1,1,1], "records":"BAABAAAAAAQAAAgAAAA"});
    let rows = json!([{"id":"한😀","body":"x".repeat(254)}, {"id":"한😀","body":"\u{0}"}]);
    let projected = MemoryAnalysis::project_rows(rows.as_array().unwrap().iter()).unwrap();
    let expected = MemoryAnalysis::plans(&projected).unwrap();
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-output", p);
    assert_eq!(run(&input), Some(json!({"plans":expected})));
    for (path, bad) in [
        ("/column_bytes", json!([1, 1, 2])),
        ("/column_bytes/0", json!(0)),
        ("/column_bytes/1", json!(9)),
        ("/column_bytes/2", json!(true)),
        ("/columns", json!(false)),
        ("/records", json!("")),
        ("/records", json!("BAABAAAAAAQAAAgAAA")),
        ("/records", json!("BAABAAAAAAQAAAgAAAB")),
        ("/records", json!("AQABAAAAAAQAAAgAAAA")),
    ] {
        let mut invalid = input.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
}

#[test]
fn dense_output_columns_fit_in_one_request_and_one_response() {
    let input = json!({"unicode":MemoryTerms::version(), "widths":true, "columns":true,
        "column_bytes":[1,1,1,1,1,1], "records":"IgMEBQUE".repeat(60_000)});
    assert!(MemoryJson::projection_fits(&input));
    let output = MemoryAnalysis::evaluate("analysis-output", &input).unwrap();
    assert!(MemoryJson::projection_fits(&output));
    assert_eq!(output["plans"]["layouts"], json!([OUTPUT_FIELDS]));
    assert_eq!(output["plans"]["rows"].as_array().unwrap().len(), 60_000);
}

#[test]
fn output_columns_match_original_character_costs_without_ranking_or_ids() {
    let rows = json!([{"id":"한😀","source":"x"}, {"id":"한😀","body":"\u{0}"},
                      {"id":""}, {"body":"\n"}, {}]);
    let projected = MemoryAnalysis::project_rows(rows.as_array().unwrap().iter()).unwrap();
    let expected = MemoryAnalysis::plans(&projected).unwrap();
    let input = json!({"unicode":MemoryTerms::version(), "widths":true, "columns":true,
        "records":[[4,null,null,3,null,null], [4,null,8,null,null,null],
                   [2,null,null,null,null,null], [null,null,4,null,null,null],
                   [null,null,null,null,null,null]]});
    let run = |p: &Value| MemoryAnalysis::evaluate("analysis-output", p);
    assert_eq!(run(&input), Some(json!({"plans":expected})));
    assert!(MemoryAnalysis::evaluate("analysis-recall", &input).is_none());
    for (path, bad) in [
        ("/columns", json!(false)),
        ("/widths", json!(false)),
        ("/records/1", json!([4])),
        ("/records/0/0", json!("id")),
        ("/records/1/2", json!(true)),
        ("/records/2/0", json!(1)),
        ("/records/3/2", json!(u64::MAX)),
        ("/records/4", json!({"id":"x"})),
    ] {
        let mut invalid = input.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
}

#[test]
fn large_width_reply_shares_layouts_without_collapsing_costs_or_row_positions() {
    let mut records = vec![json!(["0", 34, 3, 4, 5, 5, 4]); 18_000];
    records[1][1] = json!(35);
    records[2][6] = Value::Null;
    let request = json!({"unicode":MemoryTerms::version(),"packed":true,
        "widths":true,"records":records});
    assert!(MemoryJson::projection_fits(&request));
    let output = MemoryAnalysis::evaluate("analysis-output", &request).unwrap();
    assert!(MemoryJson::projection_fits(&output));
    let shared = &output["plans"];
    assert_eq!(
        shared["layouts"],
        json!([OUTPUT_FIELDS, &OUTPUT_FIELDS[..5]])
    );
    let rows = shared["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 18_000);
    assert_eq!(rows[0][1], 0);
    assert_eq!(rows[1][1], 0);
    assert_eq!(rows[1][0].as_u64(), rows[0][0].as_u64().map(|n| n + 1));
    assert_eq!(rows[2][1], 1);
    assert_eq!(rows[0], rows[17_999]);
    let mut full = json!({"indices":[2,0,1],"rows":[]});
    let mut row = fused_row("x");
    row["body"] = json!("x".repeat(PROJECTION_BYTES));
    full["rows"] = MemoryAnalysis::project_rows([&row, &row, &row].into_iter()).unwrap();
    MemoryAnalysis::bound_projection(&mut full).unwrap();
    assert_eq!(full["indices"], json!([2, 0, 1]));
    assert_eq!(full["plans"].as_array().unwrap().len(), 3);
}

#[test]
fn broad_selection_interns_repeated_costs_with_their_exact_layouts() {
    let count = 80_000usize;
    let plans = [
        json!([133, ["id", "body"]]),
        json!([134, ["id", "body"]]),
        json!([133, ["id"]]),
    ];
    let mut packet = json!({"indices":(0..count).rev().collect::<Vec<_>>()});
    packet["plans"] = Value::Array((0..count).map(|i| plans[i % 3].clone()).collect());
    let shared = MemoryAnalysis::share_layouts(&packet["plans"]).unwrap();
    assert!(!MemoryJson::projection_fits(
        &json!({"indices":packet["indices"],"plans":shared})
    ));
    MemoryAnalysis::bound_projection(&mut packet).unwrap();
    assert!(MemoryJson::projection_fits(&packet));
    let shared = &packet["plans"];
    assert_eq!(shared["layouts"], json!([["id", "body"], ["id"]]));
    assert_eq!(shared["rows"], json!([[133, 0], [134, 0], [133, 1]]));
    assert_eq!(shared["order"].as_array().unwrap().len(), count);
    for i in 0..count {
        assert_eq!(packet["indices"][i], count - i - 1);
        assert_eq!(shared["order"][i], i % 3);
    }
}

#[test]
fn still_oversized_plan_preserves_selection_without_a_partial_projection() {
    let mut row = fused_row("a");
    row["extra"] = json!("");
    let overhead = serde_json::to_vec(&json!({"items":[row]})).unwrap().len();
    row["extra"] = json!("x".repeat(PROJECTION_BYTES - overhead));
    let mut packet = json!({"items":[row]});
    packet["rows"] = MemoryAnalysis::project_rows([&row].into_iter()).unwrap();
    MemoryAnalysis::bound_projection(&mut packet).unwrap();
    assert!(MemoryJson::projection_fits(&packet));
    assert_eq!(packet, json!({"items":[row]}));
}

fn fused_row(id: &str) -> Value {
    json!({"id":id,"status":"active","scope":"analysis","review_on":"2099-01-01",
        "body":"conclusion","source":"checked","analysis":{"question":"Q","context":"C"}})
}

fn fused_request(records: Value) -> Value {
    json!({"unicode":MemoryTerms::version(),"scope":"analysis","today":"2026-11-15",
        "binding":{"question":"Q","context":"C"},"records":records})
}

#[test]
fn fused_selection_maps_ranked_positions_back_to_original_duplicate_indices() {
    let mut all = fused_row("all");
    all["scope"] = json!("all");
    let request = fused_request(json!([fused_row("z"), fused_row("a"), fused_row("a"), all]));
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &request),
        Some(json!({"indices":[1,2,0]}))
    );
}

#[test]
fn sparse_analysis_ranks_by_original_position_and_keeps_non_analysis_replacements() {
    let mut successor = fused_row("new");
    successor["replaces"] = json!("old");
    successor["status"] = json!("retired");
    successor.as_object_mut().unwrap().remove("analysis");
    let mut ordinary = fused_row("guide");
    ordinary.as_object_mut().unwrap().remove("analysis");
    let mut input = fused_request(json!([
        fused_row("old"),
        successor,
        ordinary,
        fused_row("z"),
        fused_row("a"),
        fused_row("a")
    ]));
    input["output"] = json!(true);
    let run = |value: &Value| MemoryAnalysis::evaluate("analysis-recall", value);
    let expected = run(&input).unwrap();
    assert_eq!(expected["indices"], json!([4, 5, 3]));
    for row in &mut input["records"].as_array_mut().unwrap()[1..3] {
        row.as_object_mut().unwrap().remove("body");
        row.as_object_mut().unwrap().remove("source");
    }
    assert!(run(&input).is_none());
    input["sparse"] = json!(true);
    assert_eq!(run(&input), Some(expected));
    assert!(MemoryAnalysis::selection(&input).is_none());
    input.as_object_mut().unwrap().remove("output");
    for row in input["records"].as_array_mut().unwrap() {
        row.as_object_mut().unwrap().remove("body");
        row.as_object_mut().unwrap().remove("source");
    }
    assert_eq!(run(&input), Some(json!({"indices":[4,5,3]})));
    input["sparse"] = json!(false);
    assert!(run(&input).is_none());
    input["sparse"] = json!(true);
    input["records"][2]["review_on"] = json!("bad");
    assert!(run(&input).is_none());
}

#[test]
fn fused_selection_preserves_eligibility_before_exact_analysis_matching() {
    let mut old = fused_row("old");
    old["analysis"] = Value::Null;
    let mut successor = fused_row("new");
    successor["status"] = json!("retired");
    successor["replaces"] = json!("old");
    let mut expired = fused_row("expired");
    expired["review_on"] = json!("2026-11-15");
    expired["analysis"] = json!(true);
    let mut different = fused_row("other");
    different["analysis"]["question"] = json!("q");
    let request = fused_request(json!([
        old,
        successor,
        expired,
        different,
        fused_row("good")
    ]));
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &request),
        Some(json!({"indices":[4]}))
    );
}

#[test]
fn fused_empty_and_nonmatching_requests_return_closed_empty_indices() {
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &fused_request(json!([]))),
        Some(json!({"indices":[]}))
    );
    let mut record = fused_row("a");
    record.as_object_mut().unwrap().remove("analysis");
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &fused_request(json!([record]))),
        Some(json!({"indices":[]}))
    );
}

#[test]
fn fused_malformed_profiles_decline_atomically() {
    let base = fused_request(json!([fused_row("a")]));
    for (field, value) in [
        ("binding", json!({"question":"Q"})),
        ("today", json!("invalid")),
        ("extra", Value::Null),
    ] {
        let mut request = base.clone();
        request[field] = value;
        assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
    }
    let mut request = base;
    request["records"][0]["analysis"] = Value::Null;
    assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
}

fn binding_request(question: &str, context: &str) -> Value {
    json!({
        "unicode": MemoryTerms::version(),
        "question": question,
        "context": context,
    })
}

fn candidate_row(scope: &str, analysis: Option<(Option<&str>, Option<&str>)>) -> Value {
    let analysis_value = match analysis {
        None => Value::Null,
        Some((question, context)) => json!({
            "question": question,
            "context": context,
        }),
    };
    json!({
        "scope": scope,
        "analysis": analysis_value,
    })
}

fn candidates_request(scope: &str, question: &str, context: &str, records: Vec<Value>) -> Value {
    json!({
        "unicode": MemoryTerms::version(),
        "scope": scope,
        "binding": {
            "question": question,
            "context": context,
        },
        "records": records,
    })
}

#[test]
fn empty_binding_returns_null_and_partial_or_blank_inputs_report_invalid() {
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-binding", &binding_request("", "")),
        Some(json!({ "binding": null }))
    );

    for (question, context) in [
        ("", "ctx"),
        ("question", ""),
        ("   ", "ctx"),
        ("question", "   "),
        ("   ", "   "),
        ("", "   "),
        ("   ", ""),
    ] {
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-binding", &binding_request(question, context)),
            Some(json!({ "invalid": true })),
            "expected invalid for ({question:?}, {context:?})"
        );
    }
}

#[test]
fn edge_spaces_trim_while_preserving_case_negation_spacing_combining_and_key_order() {
    let payload = json!({
        "context": "   env=PROD  not_cached  e\u{0301}  🦀   ",
        "question": "  Why NOT use CacheV2?  ",
        "unicode": MemoryTerms::version(),
    });
    let result = MemoryAnalysis::evaluate("analysis-binding", &payload).expect("valid binding");
    assert_eq!(
        result,
        json!({
            "binding": {
                "question": "Why NOT use CacheV2?",
                "context": "env=PROD  not_cached  e\u{0301}  🦀",
            }
        })
    );
    let keys: Vec<&str> = result["binding"]
        .as_object()
        .expect("binding object")
        .keys()
        .map(String::as_str)
        .collect();
    assert_eq!(keys, vec!["question", "context"]);
    assert_ne!(
        result["binding"]["context"],
        json!("env=PROD  not_cached  \u{00e9}  🦀")
    );
}

#[test]
fn original_300_and_301_character_limits_count_unicode_scalars_before_strip() {
    let ascii_300 = "a".repeat(300);
    let ascii_301 = "a".repeat(301);
    let astral_300 = "🦀".repeat(300);
    let astral_301 = "🦀".repeat(301);
    let padded_300 = format!("{}x", " ".repeat(299));
    let padded_301_left = format!("{}x", " ".repeat(300));
    let padded_301_right = format!("y{}", " ".repeat(300));

    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-binding",
            &binding_request(&ascii_300, &astral_300)
        ),
        Some(json!({
            "binding": {
                "question": ascii_300,
                "context": astral_300,
            }
        }))
    );
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-binding",
            &binding_request(&padded_300, &padded_300)
        ),
        Some(json!({
            "binding": {
                "question": "x",
                "context": "x",
            }
        }))
    );

    for bad in [&ascii_301, &astral_301, &padded_301_left, &padded_301_right] {
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-binding", &binding_request(bad, "ok")),
            Some(json!({ "invalid": true }))
        );
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-binding", &binding_request("ok", bad)),
            Some(json!({ "invalid": true }))
        );
    }
}

#[test]
fn controls_newlines_and_nonprintable_whitespace_reject_before_trim() {
    for ws in [
        '\n', '\r', '\t', '\u{0b}', '\u{0c}', '\u{1c}', '\u{85}', '\u{a0}', '\u{3000}',
    ] {
        assert!(PythonText::whitespace(ws));
        assert!(!PythonText::printable(ws));
    }

    for bad in [
        "\nquestion",
        "question\n",
        "\rquestion",
        "question\r\n",
        "\tquestion",
        "question\t",
        "\u{0b}question",
        "\u{0c}question",
        "\u{1c}question",
        "\u{85}question",
        "\u{a0}question",
        "question\u{a0}",
        "\u{2000}question",
        "\u{2028}question",
        "\u{2029}question",
        "\u{3000}question",
        "ques\0tion",
        "ques\u{200b}tion",
    ] {
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-binding", &binding_request(bad, "valid")),
            Some(json!({ "invalid": true })),
            "expected invalid question for {bad:?}"
        );
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-binding", &binding_request("valid", bad)),
            Some(json!({ "invalid": true })),
            "expected invalid context for {bad:?}"
        );
    }
}

#[test]
fn candidates_match_exact_scope_question_context_and_reject_near_misses() {
    let question = "Why NOT use e\u{0301}?";
    let context = "flag=1  mode=dev";
    let records = vec![
        candidate_row("task", Some((Some(question), Some(context)))),
        candidate_row("all", Some((Some(question), Some(context)))),
        candidate_row("other", Some((Some(question), Some(context)))),
        candidate_row(
            "task",
            Some((Some("why not use e\u{0301}?"), Some(context))),
        ),
        candidate_row("task", Some((Some("Why use e\u{0301}?"), Some(context)))),
        candidate_row("task", Some((Some(question), Some("flag=1 mode=dev")))),
        candidate_row(
            "task",
            Some((Some(" Why NOT use e\u{0301}? "), Some(context))),
        ),
        candidate_row("task", Some((Some("Why NOT use \u{00e9}?"), Some(context)))),
        candidate_row("task", Some((Some(question), Some("flag=1  mode=prod")))),
        candidate_row("task", Some((Some("Other?"), Some(context)))),
        candidate_row("task", Some((Some(question), Some(context)))),
    ];

    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", question, context, records.clone())
        ),
        Some(json!({ "indices": [0, 10] }))
    );
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("all", question, context, records.clone())
        ),
        Some(json!({ "indices": [1] }))
    );
    // Binding is not normalized inside analysis-candidates.
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", " Why NOT use e\u{0301}? ", context, records)
        ),
        Some(json!({ "indices": [6] }))
    );
}

#[test]
fn candidates_absent_analysis_and_null_fields_never_equal_strings() {
    let records = vec![
        candidate_row("task", None),
        candidate_row("task", Some((None, Some("ctx")))),
        candidate_row("task", Some((Some("q"), None))),
        candidate_row("task", Some((None, None))),
        candidate_row("task", Some((Some(""), Some("")))),
        candidate_row("task", Some((Some("null"), Some("null")))),
    ];

    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "q", "ctx", records.clone())
        ),
        Some(json!({ "indices": [] }))
    );
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "", "", records.clone())
        ),
        Some(json!({ "indices": [4] }))
    );
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "null", "null", records)
        ),
        Some(json!({ "indices": [5] }))
    );
}

#[test]
fn candidates_preserve_duplicate_rows_in_input_order_and_handle_empty_input() {
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "q", "c", vec![])
        ),
        Some(json!({ "indices": [] }))
    );

    let hit = candidate_row("task", Some((Some("q"), Some("c"))));
    let miss = candidate_row("task", None);
    let records = vec![
        hit.clone(),
        hit.clone(),
        miss.clone(),
        hit.clone(),
        hit.clone(),
        miss,
        hit.clone(),
        hit,
    ];
    assert_eq!(
        MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "q", "c", records)
        ),
        Some(json!({ "indices": [0, 1, 3, 4, 6, 7] }))
    );
}

#[test]
fn wrong_operation_unicode_schema_and_types_decline_before_filtering() {
    let valid_binding = binding_request("q", "c");
    let valid_row = candidate_row("task", Some((Some("q"), Some("c"))));
    let valid_candidates = candidates_request("task", "q", "c", vec![valid_row.clone()]);

    for bad_op in [
        "",
        "recall",
        "analysis",
        "analysis_binding",
        "analysis_candidates",
    ] {
        assert!(MemoryAnalysis::evaluate(bad_op, &valid_binding).is_none());
        assert!(MemoryAnalysis::evaluate(bad_op, &valid_candidates).is_none());
    }

    for non_obj in [json!(null), json!(false), json!(0), json!("x"), json!([])] {
        assert!(MemoryAnalysis::evaluate("analysis-binding", &non_obj).is_none());
        assert!(MemoryAnalysis::evaluate("analysis-candidates", &non_obj).is_none());
    }

    for bad_unicode in [json!("0.0.0"), json!(""), json!(null), json!(17)] {
        let mut b = valid_binding.clone();
        b["unicode"] = bad_unicode.clone();
        assert!(MemoryAnalysis::evaluate("analysis-binding", &b).is_none());

        let mut c = valid_candidates.clone();
        c["unicode"] = bad_unicode;
        assert!(MemoryAnalysis::evaluate("analysis-candidates", &c).is_none());
    }

    for bad_binding_payload in [
        json!({ "unicode": MemoryTerms::version(), "question": "q" }),
        json!({ "unicode": MemoryTerms::version(), "question": "q", "context": "c", "extra": 1 }),
        json!({ "unicode": MemoryTerms::version(), "question": "q", "other": "c" }),
        json!({ "unicode": MemoryTerms::version(), "question": null, "context": "" }),
        json!({ "unicode": MemoryTerms::version(), "question": "", "context": false }),
        json!({ "unicode": MemoryTerms::version(), "question": "\n", "context": 0 }),
        json!({ "unicode": MemoryTerms::version(), "question": [], "context": "c" }),
        json!({ "unicode": MemoryTerms::version(), "question": "q", "context": {} }),
    ] {
        assert!(MemoryAnalysis::evaluate("analysis-binding", &bad_binding_payload).is_none());
    }

    for bad_candidates_payload in [
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q", "context": "c" },
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q", "context": "c" },
            "records": [],
            "extra": true,
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": null,
            "binding": { "question": "q", "context": "c" },
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": null,
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q" },
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q", "context": "c", "inputs": "00" },
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": null, "context": "c" },
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q", "context": 1 },
            "records": [],
        }),
        json!({
            "unicode": MemoryTerms::version(),
            "scope": "task",
            "binding": { "question": "q", "context": "c" },
            "records": null,
        }),
    ] {
        assert!(MemoryAnalysis::evaluate("analysis-candidates", &bad_candidates_payload).is_none());
    }

    // Malformed rows must decline even when an earlier row matched or row.scope != scope.
    for bad_row in [
        json!(null),
        json!([]),
        json!({ "scope": "other" }),
        json!({ "scope": "other", "analysis": null, "id": "extra" }),
        json!({ "scope": "other", "other": null }),
        json!({ "scope": 1, "analysis": null }),
        json!({ "scope": "other", "analysis": false }),
        json!({ "scope": "other", "analysis": [] }),
        json!({ "scope": "other", "analysis": "text" }),
        json!({ "scope": "other", "analysis": { "question": "q" } }),
        json!({
            "scope": "other",
            "analysis": { "question": "q", "context": "c", "inputs": "00" }
        }),
        json!({ "scope": "other", "analysis": { "question": "q", "other": "c" } }),
        json!({ "scope": "other", "analysis": { "question": 1, "context": "c" } }),
        json!({ "scope": "task", "analysis": { "question": "miss", "context": false } }),
        json!({ "scope": "other", "analysis": { "question": "q", "context": [] } }),
    ] {
        assert!(MemoryAnalysis::evaluate(
            "analysis-candidates",
            &candidates_request("task", "q", "c", vec![valid_row.clone(), bad_row])
        )
        .is_none());
    }
}

#[test]
fn analysis_budget_counts_control_escapes_and_raw_unicode() {
    let body = (0u8..32).map(char::from).collect::<String>() + "\"\\한😀";
    let mut input = json!({"unicode":MemoryTerms::version(),"records":[{"body":body},{}]});
    let output = MemoryAnalysis::evaluate("analysis-output", &input).unwrap();
    assert_eq!(output["rows"][0]["size"], 227);
    assert_eq!(output["rows"][1]["size"], 37);
    input["records"][1]["body"] = json!(false);
    assert!(MemoryAnalysis::evaluate("analysis-output", &input).is_none());
}

#[test]
fn shortlisted_output_uses_ranked_order_and_keeps_inputs_private() {
    let mut request = fused_request(json!([fused_row("z"), fused_row("a")]));
    request["output"] = json!(true);
    let packet = MemoryAnalysis::evaluate("analysis-recall", &request).unwrap();
    assert_eq!(packet["indices"], json!([1, 0]));
    assert_eq!(packet["rows"][0]["item"]["id"], "a");
    assert!(packet["rows"][0]["item"].get("analysis").is_none());
    request["output"] = json!(false);
    assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
}

#[test]
fn ranked_analysis_distinguishes_missing_fields_from_malformed_values() {
    let mut other = fused_row("b");
    other["analysis"] = json!({"question":"different","private":[1,2]});
    let mut request = fused_request(json!([other, fused_row("a")]));
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &request),
        Some(json!({"indices":[1]}))
    );
    request["records"][0]["analysis"]["context"] = json!(false);
    assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
    request["records"][0]["analysis"] = Value::Null;
    assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
    request["records"][0]
        .as_object_mut()
        .unwrap()
        .remove("analysis");
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-recall", &request),
        Some(json!({"indices":[1]}))
    );
    request["unicode"] = json!("unsupported");
    assert!(MemoryAnalysis::evaluate("analysis-recall", &request).is_none());
}

#[test]
fn sparse_candidate_identity_requires_both_fields() {
    let mut packet = candidates_request(
        "task",
        "q",
        "c",
        vec![
            json!({"scope":"task"}),
            json!({"scope":"task","analysis":{"question":"q"}}),
            json!({"scope":"task","analysis":{"question":"q","context":"c"}}),
        ],
    );
    packet["sparse"] = json!(true);
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-candidates", &packet),
        Some(json!({"indices":[2]}))
    );
    for bad in [
        json!(null),
        json!({"unknown":"q"}),
        json!({"context":false}),
    ] {
        packet["records"][1]["analysis"] = bad;
        assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    }
}

#[test]
fn sparse_candidates_match_only_requested_fields() {
    let mut packet = candidates_request(
        "task",
        "q",
        "c",
        vec![
            json!({"scope":"task","analysis":{"question":"q"}}),
            json!({"scope":"task","analysis":{"context":"c"}}),
            json!({"scope":"other","analysis":{"context":"c"}}),
        ],
    );
    packet["sparse"] = json!(true);
    packet["records"].as_array_mut().unwrap().extend([
        json!({"scope":null,"analysis":{"question":"q"}}),
        json!({"scope":null}),
    ]);
    for (key, value, index) in [("question", "q", 0), ("context", "c", 1)] {
        packet["binding"] = json!({(key): value});
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-candidates", &packet),
            Some(json!({"indices":[index]}))
        );
    }
    packet["records"][1]["analysis"]["question"] = json!(null);
    for (key, index) in [("question", 1), ("context", 0)] {
        packet["binding"] = json!({(key): null});
        assert_eq!(
            MemoryAnalysis::evaluate("analysis-candidates", &packet),
            Some(json!({"indices":[index]}))
        );
    }
    packet["records"][2]["analysis"] = json!(null);
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-candidates", &packet),
        Some(json!({"indices":[0]}))
    );
    packet["records"][2]["scope"] = json!("task");
    assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    packet["records"][2] = json!({"scope":"other","analysis":{"context":"c"}});
    packet["presence"] = json!(true);
    assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    packet["binding"] = json!({});
    packet["records"].as_array_mut().unwrap().extend([
        json!({"scope":"task"}),
        json!({"scope":"task","analysis":{}}),
    ]);
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-candidates", &packet),
        Some(json!({"indices":[0,1,6]}))
    );
    packet["records"] = json!([{"scope":"task","analysis":true},{"scope":"other","analysis":true}]);
    assert_eq!(
        MemoryAnalysis::evaluate("analysis-candidates", &packet),
        Some(json!({"indices":[0]}))
    );
    packet["records"][0]["analysis"] = json!(false);
    assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    packet.as_object_mut().unwrap().remove("presence");
    packet["binding"] = json!({"question":"q"});
    packet["records"][0]["analysis"] = json!(true);
    assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    for bad in [json!({}), json!({"unknown":"q"}), json!({"question":false})] {
        packet["binding"] = bad;
        assert!(MemoryAnalysis::evaluate("analysis-candidates", &packet).is_none());
    }
}
