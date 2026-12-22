use super::*;
use crate::memory_terms::MemoryTerms;

#[test]
fn joined_cli_body_boundaries_preserve_spaces_and_never_return_source_text() {
    let mut input = json!({"all_matches":true,"body_ends":[5,5],"ranking":{
        "scope":"task","today":"2026-12-22","unicode":MemoryTerms::version(),
        "context":["retry",""], "lexical":{"parts":["한","","😀","docs","retry","notes"],
            "entries":[[0,1,2,1,3,1],[4,5,1]]},
        "records":[{"id":"old","status":"retired","scope":"task","review_on":"2099-01-01","slot":0},
                   {"id":"a","status":"active","scope":"task","review_on":"2099-01-01","slot":1,"replaces":"old"}]
    }});
    let run = |p: &Value| MemoryContext::evaluate(p).unwrap();
    let expected = json!({"candidates":[1],"parent_indices":[0],"previous":["한  😀 "]});
    assert_eq!(run(&input), expected);
    input["ranking"]["lexical"] = json!("WyLtlZwgIPCfmIAgIGRvY3MgIiwicmV0cnkgbm90ZXMgIl0");
    assert_eq!(run(&input), expected);
    for bad in [
        json!([5]),
        json!([true, 5]),
        json!([6, 5]),
        json!([10, 5]),
        json!([99999, 5]),
    ] {
        input["body_ends"] = bad;
        assert_eq!(run(&input), json!({"candidates":[1],"parent_indices":[0]}));
    }
}

#[test]
fn evidence_handoff_skips_only_rows_that_cannot_fit_without_status() {
    let mut large = row("a", "short");
    large["not_when"] = json!("\u{0}".repeat(210));
    large["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    let mut input = payload(json!([large, row("b", "next")]));
    input["render"] = json!(true);
    assert!(MemoryContext::evaluate(&input).is_none());
    input["evidence"] = json!(true);
    let plain = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(plain["lines"].as_array().unwrap().len(), 1);
    assert!(plain["lines"][0].as_str().unwrap().contains("next"));
    input["records"][1]["source_files"] = input["records"][0]["source_files"].clone();
    let handoff = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(handoff["selected"].as_array().unwrap().len(), 1);
    assert_eq!(handoff["selected"][0]["id"], "b");
    input["indexed"] = json!(true);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"indices":[1]}))
    );
    input["limits"]["chars"] = json!(2000);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"indices":[0,1]}))
    );
}

#[test]
fn all_projected_fields_respect_the_remaining_character_budget() {
    let exact = json!({"id":"😀","body":"😀","source":"😀","review_on":"😀",
        "scope":"task","status":"active","not_when":"😀","applies_when":"😀"});
    let size: usize = REQUIRED
        .into_iter()
        .chain(OPTIONAL)
        .map(|key| key.len() + 9)
        .sum();
    let limits = json!({"items":1,"chars":size,"previous":8});
    for key in REQUIRED.into_iter().chain(OPTIONAL) {
        let mut large = exact.clone();
        large[key] = json!("x".repeat(8000));
        let records = vec![large, exact.clone()];
        let output = MemoryContext::project(&records, &[0, 1], &limits, true).unwrap();
        assert_eq!(output.len(), 1);
        assert_eq!(output[0].as_str().unwrap().chars().count(), size + 2);
        assert!(MemoryContext::project(&records, &[0], &limits, true)
            .unwrap()
            .is_empty());
    }
}

fn row(id: &str, body: &str) -> Value {
    json!({"id":id,"body":body,"source":"checked","review_on":"2099-01-01",
        "status":"active","scope":"task"})
}

fn payload(records: Value) -> Value {
    json!({"unicode":MemoryTerms::version(),"scope":"task","today":"2026-01-01",
        "context":"","records":records,"limits":{"items":3,"chars":1200,"previous":160}})
}

fn assert_indexed_widths(input: &Value) {
    let mut packed = input.clone();
    let columns = &mut packed["widths"]["columns"];
    columns["body"] = json!({"values":[3,9],"slots":"AAAAAAE"});
    columns["prefix"] = json!({"values":[null,7],"slots":"AAAAAAE"});
    columns["sourced"] = json!({"values":[false,true],"slots":"AAEAAAA"});
    assert_eq!(
        MemoryContext::evaluate(&packed),
        MemoryContext::evaluate(input)
    );
    for (path, bad) in [
        ("/body/slots", json!("AA")),
        ("/body/slots", json!("AAAAAAI")),
        ("/body/slots", json!("AAAAAAA")),
        ("/body/slots", json!("AQAAAAA")),
        ("/body/slots", json!("AAAAAAF")),
        ("/body/values", json!([3, 3])),
        ("/body/values/1", json!(1)),
        ("/prefix/values/1", json!(8)),
        ("/sourced/values/0", json!(0)),
    ] {
        let mut invalid = packed.clone();
        *invalid["widths"]["columns"].pointer_mut(path).unwrap() = bad;
        assert!(MemoryContext::evaluate(&invalid).is_none(), "{path}");
    }
}

#[test]
fn compact_widths_keep_only_the_prefix_and_first_four_status_costs() {
    let fields = json!({"id":3,"body":3,"source":3,"review_on":12});
    let widths = (0..7)
        .map(|i| json!({"fields":fields,"sourced":i>0 && i<6}))
        .collect::<Vec<_>>();
    let records = ["0", "a", "b", "c", "d", "e", "z"].map(|id| {
        json!({
            "id":id,"scope":"task","review_on":"2099-01-01","status":"active"
        })
    });
    let mut packet = json!({
        "ranking":{"records":records,"unicode":MemoryTerms::version(),"context":["",""],
            "scope":"task","today":"2026-01-01","sparse":true},
        "widths":widths, "limits":{"previous":4,"items":3,"chars":1200}});
    packet["ranking"]["records"][2]["replaces"] = json!("z");
    packet["widths"][6]["fields"]["body"] = json!(9);
    packet["widths"][6]["prefix"] = json!(7);
    let size = r#"{"id": "a", "body": "x", "source": "s", "review_on": "2099-01-01"}"#.len();
    let clipped = size + "previously".len() + 6 + 8;
    let reply = MemoryContext::evaluate(&packet).unwrap();
    assert_eq!(reply["candidates"], json!([0, 1, 2, 3, 4, 5]));
    assert_eq!(reply["parent_indices"], json!([6]));
    assert_eq!(reply["window"], json!([size, size, clipped, size, size]));
    packet["limits"]["items"] = json!(1);
    assert_eq!(
        MemoryContext::evaluate(&packet).unwrap()["candidates"],
        json!([0])
    );
    assert!(MemoryContext::evaluate(&packet)
        .unwrap()
        .get("window")
        .is_none());
}

#[test]
fn compact_context_charges_last_parent_and_preserves_lazy_shorter_fallbacks() {
    let fields = json!({"id":3,"body":3,"source":3,"review_on":12});
    let width = json!({"fields":fields,"sourced":false});
    let row = json!({"id":"a","scope":"task","status":"active","review_on":"2099-01-01"});
    let mut packet = json!({
        "ranking":{"records":[row,row,row,row,row],"unicode":MemoryTerms::version(),
            "context":["",""],"scope":"task","today":"2026-01-01","sparse":true},
        "widths":[width,width,width,width,width],
        "limits":{"previous":4,"items":2,"chars":0}});
    let records = &mut packet["ranking"]["records"];
    records[1]["id"] = json!("b");
    records[1]["replaces"] = json!("z");
    records[2]["id"] = json!("c");
    records[3]["id"] = json!("z");
    records[4]["id"] = json!("z");
    records[4]["status"] = json!("retired");
    packet["widths"][1]["sourced"] = json!(true);
    packet["widths"][4]["fields"]["body"] = json!(9); // 한, quote, newline, emoji, x
    packet["widths"][4]["prefix"] = json!(7);
    let fixed = r#"{"id": "a", "body": "x", "source": "s", "review_on": "2099-01-01"}"#;
    let prior = r#", "previously": "한\"\n…""#;
    let exact = 2 * fixed.len() + prior.chars().count();
    for (budget, expected) in [(exact - 1, vec![0, 2]), (exact, vec![0, 1, 2])] {
        packet["limits"]["chars"] = json!(budget);
        let parents = if budget == exact { vec![4] } else { vec![] };
        assert_eq!(
            MemoryContext::evaluate(&packet),
            Some(json!({"candidates":expected, "parent_indices":parents}))
        );
        let mut packed = packet.clone();
        let widths = &packet["widths"];
        packed["widths"] = json!({"columns":{
            "id":3,"body":{"default":3,"changes":[[4,9]]},"source":3,"review_on":12,
            "applies_when":null,"not_when":null,"prefix":{"default":null,"changes":[[4,7]]},
            "sourced":{"default":false,"changes":[[1,true]]}}});
        assert_eq!(
            MemoryContext::evaluate(&packed),
            MemoryContext::evaluate(&packet)
        );
        for (pointer, bad) in [
            ("/widths/columns/body/default", json!(1)),
            ("/widths/columns/body/changes", json!([])),
            ("/widths/columns/body/changes", json!([[4, 9], [4, 9]])),
            ("/widths/columns/body/changes", json!([[4, 9], [0, 7]])),
            ("/widths/columns/sourced/changes/0/0", json!(5)),
            ("/widths/columns/sourced/changes/0/1", json!(false)),
            ("/widths/columns/sourced/changes/0/1", json!(1)),
            ("/widths/columns/prefix/changes/0/1", json!(8)),
        ] {
            let mut invalid = packed.clone();
            *invalid.pointer_mut(pointer).unwrap() = bad;
            assert!(MemoryContext::evaluate(&invalid).is_none(), "{pointer}");
        }
        packed["widths"] = json!({"columns":{
            "id":3,"body":[3,3,3,3,9],"source":3,"review_on":12,
            "applies_when":null,"not_when":null,"prefix":[null,null,null,null,7],
            "sourced":[false,true,false,false,false]}});
        assert_indexed_widths(&packed);
        assert_eq!(
            MemoryContext::evaluate(&packed),
            MemoryContext::evaluate(&packet)
        );
        for (pointer, bad) in [
            ("/widths/columns/body", json!([3, 3])),
            ("/widths/columns/id", Value::Null),
            ("/widths/columns/review_on", json!(u64::MAX)),
            ("/widths/columns/applies_when", json!(1)),
            ("/widths/columns/not_when", json!(false)),
            ("/widths/columns/prefix/4", json!(8)),
            ("/widths/columns/sourced/3", json!(0)),
        ] {
            let mut invalid = packed.clone();
            *invalid.pointer_mut(pointer).unwrap() = bad;
            assert!(MemoryContext::evaluate(&invalid).is_none(), "{pointer}");
        }
        packed["widths"]["columns"]["applies_when"] = json!([null, 2, null, null, null]);
        assert_eq!(
            MemoryContext::evaluate(&packed),
            Some(json!({"candidates":[0,2],"parent_indices":[]}))
        );
        packed["widths"] = json!({
            "entries":[widths[4],widths[1],widths[0]],"slots":[2,1,2,2,0]
        });
        assert_eq!(
            MemoryContext::evaluate(&packed),
            MemoryContext::evaluate(&packet)
        );
        for (pointer, bad) in [
            ("/widths/slots", json!([2, 1])),
            ("/widths/slots/4", json!(3)),
            ("/widths/slots/0", json!(false)),
            ("/widths/slots/2", json!(-1)),
            ("/widths/entries/0/prefix", json!(8)),
        ] {
            let mut invalid = packed.clone();
            *invalid.pointer_mut(pointer).unwrap() = bad;
            assert!(MemoryContext::evaluate(&invalid).is_none(), "{pointer}");
        }
    }
    packet["widths"][1]["sourced"] = json!(false);
    assert_eq!(
        MemoryContext::evaluate(&packet),
        Some(json!({"candidates":[0,1],"parent_indices":[4]}))
    );
    let mut shared = packet.clone();
    shared["limits"]["chars"] = json!(4096);
    shared["ranking"]["records"][0]["replaces"] = json!("z");
    assert_eq!(
        MemoryContext::evaluate(&shared),
        Some(json!({"candidates":[0,1],"parent_indices":[4]}))
    );
    shared["ranking"]["records"][0]["replaces"] = json!("missing");
    assert_eq!(
        MemoryContext::evaluate(&shared),
        Some(json!({"candidates":[0,1],"parent_indices":[4],"missing_parents":true}))
    );
    shared["ranking"]["records"][0]
        .as_object_mut()
        .unwrap()
        .remove("replaces");
    shared["ranking"]["records"][3]["id"] = json!("");
    shared["ranking"]["records"][3]["status"] = json!("retired");
    assert_eq!(
        MemoryContext::evaluate(&shared),
        Some(json!({"candidates":[0,1]}))
    );
    shared["limits"]["items"] = json!(0);
    assert_eq!(
        MemoryContext::evaluate(&shared),
        Some(json!({"candidates":[]}))
    );
    for (pointer, bad) in [
        ("/ranking/context", json!("search")),
        ("/widths/2/fields/id", json!(u64::MAX)),
        ("/widths/4/prefix", json!(8)),
        ("/widths/1/sourced", json!(1)),
        ("/limits/previous", json!(0)),
        ("/widths", json!([])),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(pointer).unwrap() = bad;
        assert!(MemoryContext::evaluate(&invalid).is_none(), "{pointer}");
    }
}

#[test]
fn predecessor_index_ignores_unreferenced_ids_and_uses_last_duplicate() {
    let records = vec![row("a", "old"), row("b", "unused"), row("a", "latest")];
    let empty = MemoryContext::predecessors(&records, HashSet::new());
    assert_eq!(empty.capacity(), 0);
    let found = MemoryContext::predecessors(&records, HashSet::from(["a", "missing"]));
    assert_eq!(found.len(), 1);
    assert!(std::ptr::eq(found["a"], &records[2]));
}

#[test]
fn measurement_matches_escaped_json_and_previous_clipping_at_exact_budget() {
    let mut current = row("new", &('\0'..='\u{1f}').collect::<String>());
    current["applies_when"] = json!("한😀\"\\");
    current["replaces"] = json!("old");
    let rows = vec![row("old", "가나다라"), current];
    let mut limits = json!({"items":1,"chars":1000,"previous":3});
    let rendered = MemoryContext::project(&rows, &[1], &limits, true).unwrap();
    let payload = &rendered[0].as_str().unwrap()[2..];
    let size = payload.chars().count();
    for budget in [size - 1, size] {
        limits["chars"] = json!(budget);
        let measure =
            MemoryContext::projector(&rows, &limits, false, |_, _, text, bytes, count| {
                assert!(text.is_none());
                (bytes, count)
            })
            .unwrap();
        let expected = if budget < size {
            vec![]
        } else {
            vec![(payload.len(), size)]
        };
        assert_eq!(measure(&[1]), Some(expected));
    }
}

#[test]
fn measurement_only_receives_emitted_rows_and_exact_utf8_sizes() {
    let records = vec![row("a", &"x".repeat(8000)), row("b", "한😀\n")];
    let limits = json!({"items":1,"chars":200,"previous":8});
    let measure =
        MemoryContext::projector(&records, &limits, false, |record, _, text, bytes, count| {
            assert!(text.is_none());
            (record["id"].as_str(), bytes, count)
        })
        .unwrap();
    let lines = MemoryContext::project(&records, &[0, 1], &limits, true).unwrap();
    let text = &lines[0].as_str().unwrap()[2..];
    assert!(text.len() > text.chars().count());
    assert_eq!(
        measure(&[0, 1]),
        Some(vec![(Some("b"), text.len(), text.chars().count())])
    );
    assert_eq!(measure(&[0]), Some(vec![]));
    assert!(measure(&[2]).is_none());
}

#[test]
fn preloaded_evidence_hands_off_only_ranked_positions() {
    let mut sourced = row("a", "same");
    sourced["source_files"] = json!([{"path":"src/a.rs","blob":"a".repeat(40)}]);
    let mut request = payload(json!([row("z", "other"), sourced, row("a", "same")]));
    request["render"] = json!(true);
    request["indexed"] = json!(true);
    assert!(MemoryContext::evaluate(&request).is_none());
    request["evidence"] = json!(true);
    assert_eq!(
        MemoryContext::evaluate(&request),
        Some(json!({"indices":[1,2,0]}))
    );
    request["context"] = json!("other");
    assert!(MemoryContext::evaluate(&request)
        .unwrap()
        .get("lines")
        .is_some());
    request["indexed"] = json!(false);
    assert!(MemoryContext::evaluate(&request).is_none());
}

#[test]
fn projected_key_order_and_last_duplicate_predecessor_match_python() {
    let mut first = row("old", "first");
    first["status"] = json!("retired");
    let mut last = row("old", "😀😀😀😀");
    last["status"] = json!("retired");
    let mut current = row("new", "body");
    current["replaces"] = json!("old");
    current["applies_when"] = json!("condition");
    current["not_when"] = json!("exception");
    let mut request = payload(json!([first, last, current]));
    request["limits"]["previous"] = json!(3);
    let result = MemoryContext::evaluate(&request).unwrap();
    let item = &result["items"][0];
    assert_eq!(item["previously"], "😀😀…");
    assert_eq!(
        item.as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        [
            "id",
            "body",
            "source",
            "review_on",
            "applies_when",
            "not_when",
            "previously"
        ]
    );
}

#[test]
fn oversized_utf8_skips_without_hiding_source_checks_or_charging_later_rows() {
    let mut small = row("b", "😀");
    small["not_when"] = json!("한글\n\u{0}");
    let mut input = payload(json!([small]));
    input["render"] = json!(true);
    let expected = MemoryContext::evaluate(&input).unwrap();
    let text = expected["lines"][0].as_str().unwrap();
    assert!(text.ends_with(r#""not_when": "한글\n\u0000"}"#));
    input["limits"]["chars"] = json!(text.chars().count() - 2);
    input["records"]
        .as_array_mut()
        .unwrap()
        .insert(0, row("a", &"😀".repeat(4000)));
    assert_eq!(MemoryContext::evaluate(&input), Some(expected));
    input["records"][0]["source_files"] = json!([{"path":"a"}]);
    assert!(MemoryContext::evaluate(&input).is_none());
}

#[test]
fn python_spacing_and_scalar_length_control_exact_budget_boundaries() {
    let body = "한글😀\n\t\\\"";
    let golden =
        r#"{"id": "b", "body": "한글😀\n\t\\\"", "source": "checked", "review_on": "2099-01-01"}"#;
    let size = golden.chars().count();
    let mut request = payload(json!([
        row("a", &"x".repeat(2000)),
        row("b", body),
        row("c", body)
    ]));
    request["limits"]["chars"] = json!(size);
    assert_eq!(
        MemoryContext::evaluate(&request).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        MemoryContext::evaluate(&request).unwrap()["items"][0]["id"],
        "b"
    );
    request["limits"]["chars"] = json!(size - 1);
    assert_eq!(MemoryContext::evaluate(&request), Some(json!({"items":[]})));
    request["limits"]["chars"] = json!(2 * size);
    assert_eq!(
        MemoryContext::evaluate(&request).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn empty_and_zero_item_requests_keep_selection_validation() {
    assert_eq!(
        MemoryContext::evaluate(&payload(json!([]))),
        Some(json!({"items":[]}))
    );
    let mut request = payload(json!([row("a", "body")]));
    request["limits"]["items"] = json!(0);
    assert_eq!(MemoryContext::evaluate(&request), Some(json!({"items":[]})));
    request["records"][0]["review_on"] = json!("invalid");
    assert!(MemoryContext::evaluate(&request).is_none());
}

#[test]
fn source_backed_or_custom_rendering_profiles_decline_atomically() {
    let base = payload(json!([row("a", "body")]));
    for (field, value) in [
        ("source_files", json!([{"path":"never-read","blob":"old"}])),
        ("source_files", Value::Null),
        ("body", json!(1)),
        ("applies_when", json!(false)),
    ] {
        let mut request = base.clone();
        request["records"][0][field] = value;
        assert!(MemoryContext::evaluate(&request).is_none(), "{field}");
    }
    for (field, value) in [
        ("items", json!(true)),
        ("chars", json!(-1)),
        ("previous", json!(0)),
        ("extra", json!(0)),
    ] {
        let mut request = base.clone();
        request["limits"][field] = value;
        assert!(MemoryContext::evaluate(&request).is_none(), "{field}");
    }
}

#[test]
fn empty_predecessor_ids_and_optional_empty_strings_are_preserved() {
    let mut old = row("", "empty id");
    old["status"] = json!("retired");
    let mut current = row("new", "body");
    current["applies_when"] = json!("");
    let result = MemoryContext::evaluate(&payload(json!([old, current]))).unwrap();
    assert_eq!(result["items"][0]["previously"], "empty id");
    assert_eq!(result["items"][0]["applies_when"], "");
}

#[test]
fn mixed_store_checks_sources_only_for_selected_rows() {
    let mut evidence = row("e", "private analysis");
    evidence["scope"] = json!("analysis");
    evidence["source_files"] = json!([{"path":"target.py","blob":"old"}]);
    let mut input = payload(json!([evidence, row("a", "task note")]));
    input["render"] = json!(true);
    let mut plain = payload(json!([row("a", "task note")]));
    plain["render"] = json!(true);
    let expected = MemoryContext::evaluate(&plain).unwrap();
    assert_eq!(MemoryContext::evaluate(&input), Some(expected));
    input["scope"] = json!("analysis");
    assert!(MemoryContext::evaluate(&input).is_none());
    input["scope"] = json!("task");
    input["records"][0]["source_files"] = Value::Null;
    assert!(MemoryContext::evaluate(&input).is_none());
}

#[test]
fn filled_prefix_skips_evidence_handoff_only_when_rows_fit() {
    let mut later = row("z", "source");
    later["source_files"] = json!([{"path":"file","blob":"a".repeat(40)}]);
    let mut input = payload(json!([row("a", "plain"), later]));
    input["limits"]["items"] = json!(1);
    input["render"] = json!(true);
    let expected = MemoryContext::evaluate(&input).unwrap();
    input["evidence"] = json!(true);
    assert_eq!(MemoryContext::evaluate(&input), Some(expected));
    input["records"][0]["body"] = json!("한".repeat(1201));
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["selected"][1]["id"], "z");
    assert!(packet.get("lines").is_none());
    input["limits"]["items"] = json!(0);
    assert_eq!(MemoryContext::evaluate(&input), Some(json!({"lines":[]})));
}

#[test]
fn evidence_handoff_keeps_ranked_fields_and_only_linked_bodies() {
    let mut current = row("new", "check");
    current["source_files"] = json!([{"path":"target.py","blob":"a".repeat(40)}]);
    current["replaces"] = json!("old");
    current["analysis"] = json!({"inputs":"private"});
    let mut input = payload(json!([row("old", "earlier"), current]));
    input["render"] = json!(true);
    assert!(MemoryContext::evaluate(&input).is_none());
    input["evidence"] = json!(true);
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["previous"], json!({"old":"earlier"}));
    assert_eq!(packet["selected"].as_array().unwrap().len(), 1);
    assert_eq!(packet["selected"][0]["id"], "new");
    assert!(packet["selected"][0].get("analysis").is_none());
    input["limits"]["previous"] = json!(0);
    assert!(MemoryContext::evaluate(&input).is_none());
}

#[test]
fn predecessor_transport_counts_scalars_and_keeps_exact_boundary() {
    let old = row("old", "한😀e\u{301}");
    let mut current = row("new", "current");
    current["source_files"] = json!([{"path":"a","blob":"b"}]);
    current["replaces"] = json!("old");
    let mut input = payload(json!([old, current]));
    input["render"] = json!(true);
    input["evidence"] = json!(true);
    for (limit, expected) in [
        (1, "…"),
        (3, "한😀…"),
        (4, "한😀e\u{301}"),
        (5, "한😀e\u{301}"),
    ] {
        input["limits"]["previous"] = json!(limit);
        let packet = MemoryContext::evaluate(&input).unwrap();
        assert_eq!(packet["previous"]["old"], expected);
    }
    assert!(MemoryContext::previous_body(&old, 0).is_none());
    assert!(MemoryContext::previous_body(&json!({"body":false}), 2).is_none());
}

#[test]
fn rendered_parts_rank_like_joined_context() {
    let mut input = payload(json!([row("a", "other"), row("b", "needle")]));
    input["render"] = json!(true);
    input["context"] = json!(" 요약 needle 파일");
    let expected = MemoryContext::evaluate(&input).unwrap();
    input["context"] = json!(["", "요약", "needle", "파일"]);
    assert_eq!(MemoryContext::evaluate(&input), Some(expected));
    for invalid in [json!([]), json!(["only"]), json!(["", "", null])] {
        input["context"] = invalid;
        assert!(MemoryContext::evaluate(&input).is_none());
    }
}

#[test]
fn oversized_suffix_is_skipped_without_losing_previous_body() {
    let mut first = row("a", "source");
    first["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    let old = row("d", &"x".repeat(1500));
    let mut next = row("c", "next");
    next["replaces"] = json!("d");
    let mut packet = payload(json!([first, row("b", &"y".repeat(1500)), next, old]));
    packet["render"] = json!(true);
    packet["evidence"] = json!(true);
    let result = MemoryContext::evaluate(&packet).unwrap();
    assert_eq!(result["selected"].as_array().unwrap().len(), 2);
    assert_eq!(
        result["previous"]["d"],
        json!(format!("{}…", "x".repeat(159)))
    );
    packet["indexed"] = json!(true);
    assert_eq!(
        MemoryContext::evaluate(&packet),
        Some(json!({"indices":[0,2]}))
    );
    packet["records"][1]["replaces"] = json!(["invalid"]);
    assert!(MemoryContext::evaluate(&packet).is_none());
}

#[test]
fn indexed_parent_positions_choose_last_duplicate_and_defer_missing_links() {
    let mut current = row("a", "now");
    current["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    current["replaces"] = json!("z");
    let mut packet = payload(json!([row("z", "old"), current, row("z", "newer")]));
    for flag in ["render", "evidence", "indexed", "parents"] {
        packet[flag] = json!(true);
    }
    assert_eq!(
        MemoryContext::evaluate(&packet),
        Some(json!({"indices":[1],"parents":{"z":2}}))
    );
    packet["records"][1]["replaces"] = json!("missing");
    let legacy = MemoryContext::evaluate(&packet).unwrap();
    assert!(legacy.get("parents").is_none());
    packet.as_object_mut().unwrap().remove("indexed");
    assert!(MemoryContext::evaluate(&packet).is_none());
}

#[test]
fn prepared_positions_charge_last_clipped_predecessor_before_handoff() {
    let mut current = row("b", "now");
    current["replaces"] = json!("old");
    current["source_files"] = json!([{"path":"checked","blob":"a".repeat(40)}]);
    let mut last = row("old", "😀\"\nabc");
    last["status"] = json!("retired");
    let mut input = payload(json!([
        row("a", "prefix"),
        current,
        row("c", "tail"),
        row("old", "x"),
        last
    ]));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        input[key] = json!(true);
    }
    input["limits"]["previous"] = json!(4);
    let records = input["records"].as_array().unwrap();
    let lines = MemoryContext::project(records, &[0, 2], &input["limits"], true).unwrap();
    let base = MemoryContext::base(&records[1], Some(&json!("😀\"\n…"))).unwrap();
    let exact = lines[0].as_str().unwrap().chars().count() - 2 + base.chars().count();
    input["limits"]["chars"] = json!(exact);
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["indices"], json!([1, 2]));
    assert_eq!(packet["parents"], json!({"old":4}));
    assert_eq!(packet["bases"][0], base);
    input["limits"]["chars"] = json!(exact - 1);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"lines":lines}))
    );
    // The next source still needs status. A skipped parent must not leak
    // into the Python validation set or force a full lookup.
    input["records"][2]["source_files"] = json!([{"path":"next","blob":"b".repeat(40)}]);
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["indices"], json!([2]));
    assert_eq!(packet["parents"], json!({}));
    input["records"][1]["replaces"] = json!("missing");
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["parents"], json!({}));
    assert_eq!(packet["missing_parents"], true);
    assert_eq!(
        packet["bases"][0],
        MemoryContext::base(&input["records"][1], None).unwrap()
    );
}

#[test]
fn store_context_charges_previous_before_source_and_emits_new_plain_prefix() {
    let mut skipped = row("b", "skip");
    skipped["replaces"] = json!("old");
    skipped["source_files"] = json!([{"path":"never","blob":"a".repeat(40)}]);
    let mut source = row("d", "x");
    source["source_files"] = json!([{"path":"p","blob":"a".repeat(40)}]);
    let mut input = payload(json!([
        row("a", "😀"),
        skipped,
        row("c", "next"),
        source,
        row("e", "x"),
        row("old", &"\"".repeat(180))
    ]));
    for key in ["render", "evidence", "prefix", "prepared"] {
        input[key] = json!(true);
    }
    let rows = input["records"].as_array().unwrap();
    let expected = MemoryContext::project(rows, &[0, 2], &input["limits"], true).unwrap();
    let size = expected
        .iter()
        .map(|v| v.as_str().unwrap().chars().count() - 2)
        .sum::<usize>();
    let exact = MemoryContext::base(&rows[3], None).unwrap().chars().count();
    input["limits"]["chars"] = json!(size + exact);
    let result = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(result["prefix"], json!(expected));
    assert_eq!(result["prepared"][0][1][0]["path"], "p");
    assert_eq!(result["prepared"].as_array().unwrap().len(), 2);
    input["limits"]["chars"] = json!(size + exact - 1);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"lines":expected}))
    );
}

#[test]
fn repeated_long_store_fields_fit_with_id_and_source_positions() {
    let mut records = Vec::new();
    let path = vec!["문".repeat(58); 4].join("/");
    for i in 0..1600 {
        let mut record = row(&format!("{i:016x}"), &"한".repeat(490));
        record["source_files"] = json!([{"path":path,"blob":"a".repeat(40)}]);
        record["replaces"] = json!("ffffffffffffffff");
        if i == 0 {
            record["not_when"] = json!("except");
        }
        records.push(record);
    }
    records.push(row("ffffffffffffffff", "😀long"));
    let mut input = payload(Value::Array(records));
    for key in ["render", "evidence", "prefix", "prepared"] {
        input[key] = json!(true);
    }
    input["limits"]["previous"] = json!(2);
    let result = MemoryContext::evaluate(&input).unwrap();
    assert!(MemoryJson::projection_fits(&result));
    let tails = result["tails"].as_array().unwrap();
    assert_eq!(tails.len(), 2);
    let first: Value = serde_json::from_str(tails[0].as_str().unwrap()).unwrap();
    assert_eq!(first["previously"], "😀…");
    assert_eq!(first["not_when"], "except");
    assert!(first.get("id").is_none());
    assert_eq!(result["prepared"]["groups"].as_array().unwrap().len(), 1);
    let rows = result["prepared"]["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 1600);
    assert_eq!(rows[0], json!([["0000000000000000", 0], 0]));
    assert_eq!(rows[1599], json!([["000000000000063f", 1], 0]));
}

#[test]
fn large_prepared_store_keeps_shorter_alternatives_under_the_transport_limit() {
    let mut first = row("0000", "x");
    first["source_files"] = json!([{"path":"file","blob":"a".repeat(40)}]);
    let mut rows = vec![first, row("0001", "short")];
    for i in 2..802 {
        rows.push(row(&format!("{i:04}"), &"한".repeat(500)));
    }
    rows.push(row("0802", "x"));
    let mut input = payload(Value::Array(rows));
    for key in ["render", "evidence", "prefix", "prepared"] {
        input[key] = json!(true);
    }
    input["limits"]["items"] = json!(1);
    let result = MemoryContext::evaluate(&input).unwrap();
    assert!(MemoryJson::projection_fits(&result));
    let prepared = result["prepared"].as_array().unwrap();
    assert_eq!(prepared.len(), 3);
    assert!(prepared[2][0].as_str().unwrap().contains("0802"));
    input.as_object_mut().unwrap().remove("prepared");
    assert!(!MemoryJson::projection_fits(
        &MemoryContext::evaluate(&input).unwrap()
    ));
}

#[test]
fn candidate_bounds_include_every_base_that_can_trigger_an_evidence_read() {
    // Enumerate all possible extra charges on two variable rows, including
    // charges which displace an otherwise fitting candidate.
    let rows = [(2, true), (3, false), (2, true), (4, false), (1, false)];
    for budget in 0..=12 {
        for slots in 1..=3 {
            let mut bounds = vec![0; slots];
            bounds[0] = budget;
            let retained =
                rows.map(|(size, variable)| MemoryContext::reachable(&mut bounds, size, variable));
            for first in 0..=budget {
                for second in 0..=budget {
                    let mut extra = [first, second].into_iter();
                    let (mut left, mut open) = (budget, slots);
                    for (i, (size, variable)) in rows.into_iter().enumerate() {
                        let cost = size + if variable { extra.next().unwrap() } else { 0 };
                        if open != 0 && size <= left {
                            assert!(retained[i], "row {i}, budget {budget}, slots {slots}");
                            if cost <= left {
                                left -= cost;
                                open -= 1;
                            }
                        }
                    }
                }
            }
        }
    }
}

#[test]
fn prepared_tail_keeps_shorter_fallbacks_and_only_reachable_source_checks() {
    let mut source = row("b", "x");
    source["source_files"] = json!([{"path":"p","blob":"a".repeat(40)}]);
    let mut later = row("d", "longer");
    later["source_files"] = json!([{"path":"unreachable","blob":"b".repeat(40)}]);
    let mut packet = payload(json!([
        row("a", "prefix"),
        source,
        row("c", "a\nb"),
        later,
        row("e", "😀"),
        row("f", "x")
    ]));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        packet[key] = json!(true);
    }
    packet["limits"]["items"] = json!(2);
    let result = MemoryContext::evaluate(&packet).unwrap();
    assert_eq!(result["indices"], json!([1, 2, 4]));
    assert_eq!(result["prefix"].as_array().unwrap().len(), 1);
    packet["limits"]["items"] = json!(3);
    let result = MemoryContext::evaluate(&packet).unwrap();
    assert_eq!(result["indices"], json!([1, 2, 3, 4]));

    // With no definite plain row before "e", "f" can occupy a second slot.
    packet["records"][2]["source_files"] = json!([{"path":"q","blob":"a".repeat(40)}]);
    assert_eq!(
        MemoryContext::evaluate(&packet).unwrap()["indices"],
        json!([1, 2, 3, 4, 5])
    );
    packet["records"][2]
        .as_object_mut()
        .unwrap()
        .remove("source_files");

    // A plain replacement can still grow due to a superseded body.
    packet["limits"]["items"] = json!(2);
    packet["records"][2]["replaces"] = json!("z");
    packet["records"]
        .as_array_mut()
        .unwrap()
        .push(row("z", "old"));
    let result = MemoryContext::evaluate(&packet).unwrap();
    assert_eq!(result["indices"], json!([1, 2, 3, 4]));
    assert_eq!(result["parents"], json!({"z":6}));
}

#[test]
fn two_plain_prefix_lines_keep_the_last_slot_open_for_displaced_sources() {
    let mut records = vec![row("0", "first"), row("1", "second")];
    for id in ["a", "b", "c", "d", "e"] {
        let mut item = row(id, "한글");
        item["source_files"] = json!([{"path":id,"blob":id.repeat(40)}]);
        records.push(item);
    }
    let mut input = payload(Value::Array(records));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        input[key] = json!(true);
    }
    input["limits"]["items"] = json!(3);
    let result = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(result["prefix"].as_array().unwrap().len(), 2);
    assert_eq!(result["indices"], json!([2, 3, 4, 5, 6]));
    assert_eq!(result["bases"].as_array().unwrap().len(), 1);
    let extra = result["alternatives"].as_array().unwrap();
    assert_eq!(extra.len(), 3);
    for (index, base) in extra.iter().enumerate() {
        assert_eq!(
            base.as_str(),
            MemoryContext::base(&input["records"][index + 3], None).as_deref()
        );
    }
}

#[test]
fn indexed_status_window_prepares_fallbacks_and_preserves_original_slot_budget() {
    let mut records = Vec::new();
    for id in ["a", "b", "c", "d", "e"] {
        let mut item = row(id, "한\"😀");
        item["source_files"] = json!([{"path":id,"blob":id.repeat(40)}]);
        records.push(item);
    }
    records[2]["replaces"] = json!("old");
    records.push(row("old", "😀long"));
    let mut input = payload(Value::Array(records));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        input[key] = json!(true);
    }
    input["limits"]["previous"] = json!(2);
    for slots in 1..=4usize {
        input["limits"]["items"] = json!(slots);
        let actual = MemoryContext::evaluate(&input).unwrap();
        assert_eq!(actual["indices"], json!([0, 1, 2, 3, 4]));
        assert_eq!(actual["bases"].as_array().unwrap().len(), slots);
        if (2..4).contains(&slots) {
            let alternatives = actual["alternatives"].as_array().unwrap();
            assert_eq!(alternatives.len(), 4 - slots);
            assert_eq!(
                alternatives.last().unwrap().as_str(),
                MemoryContext::base(&input["records"][3], None).as_deref()
            );
            if slots == 2 {
                assert_eq!(
                    alternatives[0],
                    MemoryContext::base(&input["records"][2], Some(&json!("😀…"))).unwrap()
                );
            }
        } else {
            assert!(actual.get("alternatives").is_none());
        }
    }
    // Escaping the wire string a second time overflows only the optional tail.
    input["limits"]["items"] = json!(2);
    input["records"][2]["body"] = json!("\\".repeat(PROJECTION_BYTES / 3));
    let packet = MemoryContext::handoff(&input, &[0, 1, 2], None, Some(HashMap::new())).unwrap();
    assert_eq!(packet["bases"].as_array().unwrap().len(), 2);
    assert!(packet.get("alternatives").is_none());
    assert_eq!(packet["indices"], json!([0, 1, 2]));
}

#[test]
fn prepared_indices_bound_projection_without_dropping_later_candidates() {
    let mut current = row("b", "한\n\"");
    current["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    current["replaces"] = json!("z");
    let mut input = payload(json!([
        row("a", "prefix"),
        current,
        row("z", "old"),
        row("c", "tail"),
        row("z", "😀abc")
    ]));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        input[key] = json!(true);
    }
    input["limits"]["items"] = json!(2);
    input["limits"]["previous"] = json!(2);
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["indices"], json!([1, 3]));
    assert_eq!(packet["parents"], json!({"z":4}));
    assert_eq!(packet["prefix"].as_array().unwrap().len(), 1);
    assert_eq!(
        packet["bases"],
        json!([
            r#"{"id": "b", "body": "한\n\"", "source": "checked", "review_on": "2099-01-01", "previously": "😀…"}"#
        ])
    );
    input["records"][1]["replaces"] = json!("missing");
    let incomplete = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(incomplete["missing_parents"], true);
    assert_eq!(incomplete["indices"][0], 1);
    assert_eq!(
        incomplete["bases"][0],
        MemoryContext::base(&input["records"][1], None).unwrap()
    );
}

#[test]
fn prepared_dangling_links_charge_zero_and_keep_present_predecessors() {
    let mut current = row("a", "now");
    current["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    current["replaces"] = json!("missing");
    let mut next = row("b", "x");
    next["replaces"] = json!("z");
    let mut input = payload(json!([current, next, row("z", "old"), row("z", "last")]));
    for key in [
        "render", "evidence", "indexed", "parents", "prefix", "prepared",
    ] {
        input[key] = json!(true);
    }
    let packet = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(packet["missing_parents"], true);
    assert_eq!(packet["parents"], json!({"z":3}));
    assert_eq!(packet["indices"], json!([0, 1]));
    assert_eq!(
        packet["bases"][1],
        MemoryContext::base(&input["records"][1], Some(&json!("last"))).unwrap()
    );
    // A plain row with a missing predecessor has fixed cost. When only one
    // slot remains, no longer row can follow it even if the source is skipped.
    input["records"][1]["replaces"] = json!("gone");
    input["limits"]["items"] = json!(1);
    assert_eq!(
        MemoryContext::evaluate(&input).unwrap()["indices"],
        json!([0, 1])
    );
}

#[test]
fn mixed_prefix_returns_only_emitted_lines_and_keeps_suffix_links() {
    let mut source = row("c", "now");
    source["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    source["replaces"] = json!("old");
    let first = row("b", "한😀\n");
    let mut input = payload(json!([
        row("a", &"x".repeat(1500)),
        first,
        source,
        row("old", "then")
    ]));
    input["render"] = json!(true);
    input["prefix"] = json!(true);
    assert!(MemoryContext::evaluate(&input).is_none());
    input["evidence"] = json!(true);
    let store = MemoryContext::evaluate(&input).unwrap();
    assert_eq!(store["selected"].as_array().unwrap().len(), 1);
    assert_eq!(store["selected"][0]["id"], "c");
    assert_eq!(store["previous"], json!({"old":"then"}));
    let lines = store["prefix"].as_array().unwrap();
    assert_eq!(lines.len(), 1);
    assert!(lines[0].as_str().unwrap().contains("한😀\\n"));
    input["indexed"] = json!(true);
    input["parents"] = json!(true);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"prefix":lines,"indices":[2],"parents":{"old":3}}))
    );
    input["prefix"] = json!(false);
    assert!(MemoryContext::evaluate(&input).is_none());
    input.as_object_mut().unwrap().remove("prefix");
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"indices":[0,1,2],"parents":{"old":3}}))
    );
}

#[test]
fn mixed_prefix_charges_json_scalars_and_keeps_exact_fit_for_status() {
    let first = row("a", "😀");
    let mut source = row("b", &"x".repeat(80));
    source["source_files"] = json!([{"path":"a","blob":"a".repeat(40)}]);
    let mut input = payload(json!([first, source, row("c", "end")]));
    input["render"] = json!(true);
    input["evidence"] = json!(true);
    input["indexed"] = json!(true);
    let size: usize = input["records"]
        .as_array()
        .unwrap()
        .iter()
        .take(2)
        .map(|row| {
            MemoryContext::measure(REQUIRED.into_iter().map(|key| (key, &row[key])))
                .unwrap()
                .1
        })
        .sum();
    input["limits"]["chars"] = json!(size);
    assert_eq!(
        MemoryContext::evaluate(&input),
        Some(json!({"indices":[0,1,2]}))
    );
    input["limits"]["chars"] = json!(size - 1);
    let output = MemoryContext::evaluate(&input).unwrap();
    let lines = output["lines"].as_array().unwrap();
    assert_eq!(lines.len(), 2);
    assert!(lines[1].as_str().unwrap().contains("end"));
}
