use super::*;

#[test]
fn unlinked_canonical_ids_sort_all_group_shapes_and_reject_crossed_modes() {
    let mut packet = payload(json!([[0], [0]]));
    packet["packed"] = json!(true);
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["id_bytes"] = json!({"unlinked":"AAAAAAAAAAIAAAAAAAAAAA"});
    let run = |op, p: &Value| MemoryConsolidation::evaluate(op, p);
    let group = Some(json!({"groups":[[1,0]]}));
    assert_eq!(run("shared-source-text-groups", &packet), group);
    packet["records"] = json!([["all", 0], ["task", 0]]);
    assert_eq!(run("duplicate-text-groups", &packet), group);
    let report = |p: &Value| run("report-text-groups", p);
    packet["records"] = json!([["all", 0, 1], ["task", 0, 1]]);
    assert_eq!(
        report(&packet),
        Some(json!({"duplicates":[[1,0]],"shared_sources":[[1,0]]}))
    );
    for (key, bad) in [
        ("id_bytes", json!({"unlinked":"AAAAAAAAAAI"})),
        ("id_bytes", json!({"unlinked":"AAAAAAAAAAIAAAAAAAAAAAAA"})),
        (
            "id_bytes",
            json!({"unlinked":"AAAAAAAAAAIAAAAAAAAAAA","extra":1}),
        ),
        ("id_bytes", json!({"unlinked":true})),
        ("records", json!([["all", 0, 1], "retired"])),
        ("relations", json!(true)),
        ("id_chunks", json!([])),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = bad;
        assert!(report(&invalid).is_none(), "{key}");
    }
}

#[test]
fn chunked_ids_order_every_text_group_and_preserve_sparse_links() {
    let mut packet = payload(json!([[[0, 1], 0], [[0], 0]]));
    packet["packed"] = json!(true);
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["id_chunks"] = json!(["한😀한😀", "z"]);
    let run = |op, p: &Value| MemoryConsolidation::evaluate(op, p);
    let group = Some(json!({"groups":[[1,0]]}));
    assert_eq!(run("shared-source-text-groups", &packet), group);
    packet["records"] = json!([[[0, 1], "all", 0], [[0], "task", 0]]);
    assert_eq!(run("duplicate-text-groups", &packet), group);
    packet["records"] = json!([[[0, 1], "all", 0, 1], [[0], "task", 0, 1]]);
    let report = |p: &Value| run("report-text-groups", p);
    let mut groups = json!({"duplicates":[[1,0]],"shared_sources":[[1,0]]});
    assert_eq!(report(&packet).unwrap(), groups);
    packet["records"] = json!([[[0, 1], "all", [0], 0, 1], [[0], "task", null, 0, 1]]);
    packet["relations"] = json!(true);
    groups["findings"] = json!([{"index":1,"replacements":[0]}]);
    assert_eq!(report(&packet).unwrap(), groups);
    packet.as_object_mut().unwrap().remove("relations");
    packet["review"] = plan_payload(json!([]))["review"].clone();
    packet["profiles"] = json!([["active", "task", "2026-11-16"]]);
    packet["records"] = json!([[[0, 1], 0, [0], 0, 1], "retired", [[0], 0, null, 0, 1]]);
    let plan = report(&packet).unwrap();
    assert_eq!(plan["review"]["live"], json!([2, 0]));
    assert_eq!(
        plan["relations"]["findings"],
        json!([{"index":0,"replacements":[1]}])
    );
    for (path, bad) in [
        ("/records/0/2", json!([2])),
        ("/records/2/0", json!([1, 0])),
        ("/records/1", json!("active")),
        ("/id_chunks/0", json!(false)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(report(&invalid).is_none(), "{path}");
    }
    packet["id_bytes"] = json!("");
    assert!(report(&packet).is_none());
}

#[test]
fn report_runs_restore_each_active_id_before_reinserting_retired_positions() {
    let mut packet = plan_payload(json!([[0, 0, 1], [1, 0, 1]]));
    packet["packed"] = json!(true);
    // Identifiers two and one both replace zero. Zero has no predecessor.
    packet["id_bytes"] = json!({
        "active":{"ids":"AQAAAAAAAAACAAAAAAAAAAABAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAA","runs":[2,1]},
        "inactive":[[0,"retired"],[2,"retired"],[5,"retired"]]
    });
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["profiles"] = json!([
        ["active", "task", "2026-11-17"],
        ["pending", "all", "2026-11-16"]
    ]);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    assert_eq!(
        run(&packet),
        Some(json!({
            "review":{"live":[4,3,1],"expired":[4],"expiring":[3,1]},
            "relations":{"duplicates":[[0,1,2]],"shared_sources":[[0,1,2]],
                         "findings":[{"index":0,"replacements":[1,2]}]}
        }))
    );
    for (path, bad) in [
        ("/id_bytes/active/runs", json!([2, 2])),
        ("/id_bytes/active/runs", json!([0, 3])),
        ("/id_bytes/active/runs", json!([u64::MAX, 1])),
        ("/id_bytes/inactive/1", json!([0, "retired"])),
        ("/id_bytes/inactive/2", json!([6, "retired"])),
        ("/id_bytes/inactive/0", json!([true, "retired"])),
        ("/id_bytes/inactive/1", json!([2, "active"])),
        ("/id_bytes/inactive/1", json!([2, {}])),
        ("/id_bytes/inactive/1", json!([2, "retired", 1])),
        ("/records/0", json!([0, 0, 2])),
        ("/records/1", json!([0, 0, 1])),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet["id_bytes"]["extra"] = json!(false);
    assert!(run(&packet).is_none());
}

#[test]
fn binary_links_preserve_zero_parent_across_separate_index_spaces() {
    // 2 replaces 0, then 0 with no link.
    let ids = json!("AQAAAAAAAAACAAAAAAAAAAAAAAAAAAAAAAA");
    let mut packet = plan_payload(json!([[0, 0, 1], "retired", [1, 0, 1]]));
    packet["packed"] = json!(true);
    packet["id_bytes"] = ids;
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["profiles"] = json!([
        ["active", "task", "2026-11-17"],
        ["pending", "all", "2026-11-16"]
    ]);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    assert_eq!(
        run(&packet),
        Some(json!({
            "review":{"live":[2,0],"expired":[2],"expiring":[0]},
            "relations":{"duplicates":[[0,1]],"shared_sources":[[0,1]],
                         "findings":[{"index":0,"replacements":[1]}]}
        }))
    );
    for (path, bad) in [
        ("/id_bytes", json!("AQAAAAAAAAAC")),
        ("/id_bytes", json!("AQAAAAAAAAACAAAAAAAAAAAAAAAAAAAAAAAA")),
        ("/records/1", json!("active")),
        ("/records/0", json!([0, 0, 1, 1])),
        ("/packed", json!(false)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet.as_object_mut().unwrap().remove("profiles");
    assert!(run(&packet).is_none());
    packet.as_object_mut().unwrap().remove("review");
    packet["relations"] = json!(true);
    packet["records"] = json!([["task", 0, 1], ["all", 0, 1]]);
    assert_eq!(
        run(&packet),
        Some(json!({"duplicates":[[1,0]],"shared_sources":[[1,0]],
                    "findings":[{"index":1,"replacements":[0]}]}))
    );
    packet.as_object_mut().unwrap().remove("relations");
    assert!(run(&packet).is_none());
}

#[test]
fn profiled_report_keeps_retired_positions_and_live_relative_replacements() {
    let mut packet = plan_payload(json!([
        ["z", 0, "a", 0, 1],
        "retired",
        ["a", 1, null, 0, 1],
        ["b", 0, null, 0, 1]
    ]));
    packet["packed"] = json!(true);
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["profiles"] = json!([
        ["active", "task", "2026-11-17"],
        ["pending", "all", "2026-11-16"]
    ]);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    assert_eq!(
        run(&packet),
        Some(json!({
            "review":{"live":[2,3,0],"expired":[2],"expiring":[3,0]},
            "relations":{"duplicates":[[0,1,2]],"shared_sources":[[0,1,2]],
                         "findings":[{"index":0,"replacements":[2]}]}
        }))
    );
    for (path, bad) in [
        ("/profiles/0/2", json!("2026-11-31")),
        ("/records/0/1", json!(true)),
        ("/records/0/2", json!(1)),
        ("/records/1", json!("active")),
        ("/records/2/1", json!(2)),
        ("/records/3/4", json!(2)),
        ("/records/3", json!(["b", 0, null])),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet.as_object_mut().unwrap().remove("review");
    assert!(run(&packet).is_none());
}

#[test]
fn positional_text_rows_keep_group_and_link_order_and_reject_crossed_operations() {
    let mut input = payload(json!([["b", "task", 0, 1, "a"], ["a", "task", 0, 1, null]]));
    input["packed"] = json!(true);
    input["texts"] = json!(["one two", "Guide!"]);
    input["relations"] = json!(true);
    let run = |op, p: &Value| MemoryConsolidation::evaluate(op, p);
    assert_eq!(
        run("report-text-groups", &input),
        Some(json!({
            "duplicates":[[1,0]],"shared_sources":[[1,0]],"findings":[{"index":1,"replacements":[0]}]
        }))
    );
    input.as_object_mut().unwrap().remove("relations");
    assert!(run("report-text-groups", &input).is_none());
    input["records"] = json!([["b", "task", 0, 1], ["a", "task", 0, 1]]);
    assert_eq!(
        run("report-text-groups", &input),
        Some(json!({"duplicates":[[1,0]],"shared_sources":[[1,0]]}))
    );
    for (op, rows) in [
        (
            "duplicate-text-groups",
            json!([["b", "task", 0], ["a", "task", 0]]),
        ),
        ("shared-source-text-groups", json!([["b", 1], ["a", 1]])),
    ] {
        input["records"] = rows;
        assert_eq!(run(op, &input), Some(json!({"groups":[[1,0]]})));
        assert!(run("report-text-groups", &input).is_none());
    }
    input.as_object_mut().unwrap().remove("texts");
    assert!(run("shared-source-text-groups", &input).is_none());
}

#[test]
fn shared_text_drives_independent_and_combined_group_requests() {
    let mut report = payload(json!([
        {"id":"02","scope":"task","body":0,"source":1},
        {"id":"01","scope":"all","body":2,"source":3},
        {"id":"01","scope":"other","body":0,"source":1}
    ]));
    report["texts"] = json!(["a b c d e", "Guide!", "a b c d", "guide"]);
    let evaluate = |op, p: &Value| MemoryConsolidation::evaluate(op, p);
    let groups = json!([[1, 2, 0]]);
    let mut expected = json!({"duplicates":groups,"shared_sources":groups});
    assert_eq!(
        evaluate("report-text-groups", &report),
        Some(expected.clone())
    );
    for (op, columns, key) in [
        ("duplicate-text-groups", &["source"][..], "body"),
        (
            "shared-source-text-groups",
            &["scope", "body"][..],
            "source",
        ),
    ] {
        let mut single = report.clone();
        for row in single["records"].as_array_mut().unwrap() {
            for &column in columns {
                row.as_object_mut().unwrap().remove(column);
            }
        }
        assert_eq!(evaluate(op, &single), Some(json!({"groups":groups})));
        assert!(evaluate(op, &report).is_none());
        for bad in [json!(false), json!(-1), json!(4), json!("0")] {
            single["records"][0][key] = bad;
            assert!(evaluate(op, &single).is_none());
        }
    }
    report["relations"] = json!(true);
    assert!(evaluate("report-text-groups", &report).is_none());
    report["records"][0]["replaces"] = json!("01");
    report["records"][1]["replaces"] = Value::Null;
    report["records"][2]["replaces"] = Value::Null;
    expected["findings"] = json!([{"index":1,"replacements":[0]},{"index":2,"replacements":[0]}]);
    assert_eq!(evaluate("report-text-groups", &report), Some(expected));
    report["relations"] = json!(false);
    assert!(evaluate("report-text-groups", &report).is_none());
}

#[test]
fn date_entries_follow_original_positions_and_decline_missing_rows() {
    let row =
        |id: &str| json!({"id":id,"body":"note","scope":"task","source":"s","review_on":null});
    let rows = [row("b"), row("a")];
    let output = MemoryConsolidation::review_entries(&rows, &[1, 0], &[], 7).unwrap();
    assert_eq!(output["expired"][0]["id"], "a");
    assert_eq!(output["expired"][1]["id"], "b");
    assert_eq!(output["expiring"], json!([]));
    assert!(MemoryConsolidation::review_entries(&rows, &[], &[2], 7).is_none());
}

#[test]
fn exact_copies_keep_cross_scope_bridges_and_exclude_small_subsets() {
    let base = ["a", "b", "c", "d", "e"];
    let mut input = payload(json!([
        dup_row("a", "task", &base),
        dup_row("b", "task", &base),
        dup_row("c", "all", &base),
        dup_row("d", "all", &base),
        dup_row("e", "elsewhere", &base[..4]),
        dup_row("f", "task", &base[..3])
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &input),
        Some(json!({"groups":[[0,1,2,3,4]]}))
    );
    for index in [2, 3] {
        input["records"][index]["scope"] = json!("task");
    }
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &input),
        Some(json!({"groups":[[0,1,2,3]]}))
    );
}

#[test]
fn repeated_sources_keep_first_seen_order_when_member_ids_tie() {
    let mut rows = json!([
        {"id":"b","source":"z"}, {"id":"b","source":"a"},
        {"id":"a","source":"a"}, {"id":"a","source":"z"},
        {"id":"c","source":"unique"}
    ]);
    for normalize in [false, true] {
        let check = |rows: &Value| {
            let rows = rows.as_array()?;
            if normalize {
                MemoryConsolidation::text_groups(rows, false)
            } else {
                MemoryConsolidation::shared_source_groups(rows)
            }
        };
        assert_eq!(check(&rows), Some(json!({"groups":[[3,0],[2,1]]})));
        rows[4]["source"] = json!(false);
        assert!(check(&rows).is_none());
        rows[4]["source"] = json!("unique");
    }
}

#[test]
fn rendered_group_arrays_follow_live_indices_and_decline_missing_members() {
    let records = json!([
        {"id":"a","scope":"task","body":"alpha","source":"same","review":"2099-01-01"},
        {"id":"b","scope":"task","body":"beta","source":"same","review":"2099-01-01"}
    ]);
    let live = [&records[1], &records[0]];
    let mut relations = json!({"duplicates":[],"shared_sources":[[0,1]]});
    let render = |links: &Value| MemoryConsolidation::group_entries(&live, links);
    let mut links = json!({"findings":[{"index":1,"replacements":[0]}]});
    let replacements = MemoryConsolidation::replacement_entries(&live, &links).unwrap();
    assert_eq!(replacements[0]["id"], "a");
    assert_eq!(replacements[0]["replaced_by"], json!(["b"]));
    links["findings"][0]["replacements"][0] = json!(-1);
    assert!(MemoryConsolidation::replacement_entries(&live, &links).is_none());
    let output = render(&relations).unwrap();
    assert_eq!(output["duplicate_groups"], json!([]));
    let group = &output["shared_source_groups"][0];
    assert_eq!(group["ids"], json!(["b", "a"]));
    assert_eq!(group["records"][0]["body"], "beta");
    assert_eq!(group["records"][1]["body"], "alpha");
    relations["shared_sources"][0][1] = json!(2);
    assert!(render(&relations).is_none());
}

#[test]
fn borrowed_links_preserve_duplicate_targets_and_reject_malformed_rows() {
    let mut live = json!([
        {"id":"base","body":"first"}, {"id":"z","replaces":"base"},
        {"id":"base","body":"second"}, {"id":"a","replaces":"base"}
    ]);
    let links = MemoryUpkeep::linked_rows(live.as_array().unwrap().iter()).unwrap();
    assert_eq!(
        links,
        json!([{"index":0,"replacements":[3,1]},
        {"index":2,"replacements":[3,1]}])
    );
    live[1]["replaces"] = json!(false);
    assert!(MemoryUpkeep::linked_rows(live.as_array().unwrap().iter()).is_none());
    let invalid = json!({"unicode":MemoryTerms::version(),"records":[{"id":"a","extra":null}]});
    assert!(MemoryUpkeep::evaluate("upkeep-replacements", &invalid).is_none());
}

#[test]
fn store_unreadable_count_is_unsigned_in_both_response_modes() {
    let mut packet = store_packet(json!([]));
    for render in [false, true] {
        if render {
            packet["render"] = json!(true);
        }
        for bad in [json!(-1), json!(true), json!("2"), json!(2.5)] {
            assert!(MemoryConsolidation::store_report(&packet, &bad).is_none());
        }
        let result = MemoryConsolidation::store_report(&packet, &json!(2)).unwrap();
        let report: Value = if render {
            serde_json::from_str(result["text"].as_str().unwrap()).unwrap()
        } else {
            result["report"].clone()
        };
        assert_eq!(report["unreadable"], json!(2));
    }
}

fn plan_payload(records: Value) -> Value {
    json!({"unicode":MemoryTerms::version(),"records":records,
        "review":{"today":"2026-11-16","horizon":"2026-11-30",
                  "statuses":["active","pending","approved"]}})
}

#[test]
fn fragments_preserve_ordered_sources_across_punctuation_whitespace_and_case() {
    let mut input = plan_payload(json!([
        {"id":"b","status":"active","scope":"review","body":0,"source":2,
         "review":"2026-11-16","replaces":"a"},
        {"status":"retired"},
        {"id":"c","status":"approved","scope":"all","body":1,"source":3,
         "review":"2026-11-17","replaces":null},
        {"id":"a","status":"pending","scope":"task","body":0,"source":4,
         "review":"2026-11-15","replaces":null}
    ]));
    let parts = [
        "",
        "한",
        "two",
        "three",
        "four",
        "five",
        "ΟΣ!",
        "!",
        "guide",
        "ος\tGuide",
    ];
    let entries = json!([[1, 2, 3, 4, 5], [1, 2, 3, 4, 4], [6, 0, 7, 8], [9], [8, 6]]);
    input["texts"] = json!({"parts":parts,"entries":entries});
    let evaluate = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    let expected = json!({"review":{"live":[3,0,2],"expired":[3,0],"expiring":[2]},
        "relations":{"duplicates":[[0,1,2]],"shared_sources":[[1,2]],
                     "findings":[{"index":0,"replacements":[1]}]}});
    assert_eq!(evaluate(&input), Some(expected));
    let mut full = input.clone();
    full["texts"] = json!([
        "한 two three four five",
        "한 two three four four",
        "ΟΣ!  ! guide",
        "ος\tGuide",
        "guide ΟΣ!"
    ]);
    assert_eq!(evaluate(&input), evaluate(&full));
    let mut dense = input.clone();
    dense["texts"] = json!(concat!(
        "WyLtlZwgdHdvIHRocmVlIGZvdXIgZml2ZSIsIu2VnCB0d28gdGhyZWUgZm91ciBmb3VyIiw",
        "izp/OoyEgICEgZ3VpZGUiLCLOv8+CXHRHdWlkZSIsImd1aWRlIM6fzqMhIl0"
    ));
    let decoded = evaluate(&dense).expect("UTF-8 plans must reach date and relation analysis");
    assert_eq!(decoded["review"]["expired"], json!([3, 0]));
    assert_eq!(decoded["relations"]["shared_sources"], json!([[1, 2]]));
    assert_eq!(Some(decoded), evaluate(&full));
    // A fully supplied inactive row must still have valid slot references.
    let mut inactive = dense.clone();
    inactive["records"][2]["status"] = json!("retired");
    assert!(evaluate(&inactive).is_some());
    for (key, bad) in [("source", json!(5)), ("body", json!(false))] {
        let mut invalid = inactive.clone();
        invalid["records"][2][key] = bad;
        assert!(evaluate(&invalid).is_none());
    }
    dense["records"][2]["source"] = json!(0);
    full["records"][2]["source"] = json!(0);
    assert_eq!(evaluate(&dense), evaluate(&full));
    for value in [json!("WyJhIiwiYiJd"), json!("WzFd"), json!("4===")] {
        dense["texts"] = value;
        assert!(evaluate(&dense).is_none());
    }
    for (pointer, value) in [
        ("/texts/entries/2/0", json!(10)),
        ("/texts/entries/0", json!([])),
        ("/texts/parts/4", json!("한".repeat(250))),
        ("/records/0/body", json!(5)),
        ("/records/2/source", json!(true)),
        ("/review/render_days", json!(14)),
    ] {
        let mut bad = input.clone();
        if pointer == "/review/render_days" {
            bad["review"]["render_days"] = value;
        } else {
            *bad.pointer_mut(pointer).unwrap() = value;
        }
        assert!(evaluate(&bad).is_none(), "{pointer}");
    }
}

#[test]
fn projected_shared_entries_keep_slots_and_indices_across_inactive_rows() {
    let mut input = plan_payload(json!([
        ["b", "review", 1, 2, "a", "active", "2026-11-16"],
        "retired",
        ["a", "all", 0, 3, null, "pending", "2026-11-17"]
    ]));
    input["texts"] = json!(["one two", "One TWO!", "Guide!", "guide"]);
    input["packed"] = json!(true);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    let decisions = run(&input).unwrap();
    input["entry_days"] = json!(14);
    let result = run(&input).unwrap();
    for key in ["review", "relations"] {
        assert_eq!(result[key], decisions[key]);
    }
    assert_eq!(result["date_entries"]["expired"][0]["body"], 1);
    let soon = &result["date_entries"]["expiring"][0];
    assert_eq!(soon["source"], 3);
    assert!(soon["reason"].as_str().unwrap().contains("14 days"));
    for key in ["duplicate_groups", "shared_source_groups"] {
        let group = &result["group_entries"][key][0];
        assert_eq!(group["ids"], json!(["a", "b"]));
        assert_eq!(group["records"][0]["body"], 0);
        assert_eq!(group["records"][1]["source"], 2);
    }
    let replacement = &result["replacement_entries"][0];
    assert_eq!(replacement["body"], 0);
    assert_eq!(replacement["replaced_by"], json!(["b"]));
    for bad in [json!(false), json!(-1), json!("14"), Value::Null] {
        input["entry_days"] = bad;
        assert!(run(&input).is_none());
    }
}

#[test]
fn indexed_entry_overflow_preserves_decisions_without_partial_entries() {
    let rows = (0..3000)
        .map(|i| {
            json!([
                format!("{i:016x}"),
                "task",
                0,
                1,
                null,
                "active",
                "2026-11-16"
            ])
        })
        .collect();
    let mut input = plan_payload(Value::Array(rows));
    input["texts"] = json!(["one two", "guide"]);
    input["packed"] = json!(true);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p).unwrap();
    let decisions = run(&input);
    input["entry_days"] = json!(14);
    assert_eq!(run(&input), decisions);
}

#[test]
fn shared_text_plan_matches_inline_scope_bridges_dates_and_replacements() {
    let mut input = plan_payload(json!([
        {"id":"b","status":"active","scope":"review","body":0,"source":2,
         "review":"2026-11-16","replaces":"a"},
        {"status":"retired"},
        {"id":"c","status":"approved","scope":"all","body":1,"source":3,
         "review":"2026-11-17","replaces":null},
        {"id":"a","status":"pending","scope":"task","body":0,"source":2,
         "review":"2026-11-15","replaces":null}
    ]));
    input["texts"] = json!([
        "한 two three four five",
        "한 two three four",
        "Guide!",
        "guide"
    ]);
    let expected = json!({"review":{"live":[3,0,2],"expired":[3,0],"expiring":[2]},
        "relations":{"duplicates":[[0,1,2]],"shared_sources":[[0,1,2]],
                     "findings":[{"index":0,"replacements":[1]}]}});
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(expected)
    );
    let mut columns = input.clone();
    columns["packed"] = json!(true);
    columns["records"] = json!([
        ["b", "review", 0, 2, "a", "active", "2026-11-16"],
        "retired",
        ["c", "all", 1, 3, null, "approved", "2026-11-17"],
        ["a", "task", 0, 2, null, "pending", "2026-11-15"]
    ]);
    let run = |p: &Value| MemoryConsolidation::evaluate("report-text-groups", p);
    assert_eq!(run(&columns), run(&input));
    for (path, bad) in [
        ("/packed", json!(false)),
        ("/records/1", json!("active")),
        ("/records/3/2", json!(4)),
        ("/records/2/3", json!(false)),
        ("/records/0/4", json!(0)),
        ("/records/2", json!([])),
    ] {
        let mut invalid = columns.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    let mut inline = input.clone();
    let table = inline.as_object_mut().unwrap().remove("texts").unwrap();
    for row in inline["records"].as_array_mut().unwrap() {
        for key in ["body", "source"] {
            if let Some(index) = row[key].as_u64() {
                row[key] = table[index as usize].clone();
            }
        }
    }
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        MemoryConsolidation::evaluate("report-text-groups", &inline)
    );
    for bad in [json!(-1), json!(true), json!("0"), json!(4), Value::Null] {
        let mut packet = input.clone();
        packet["records"][3]["source"] = bad;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &packet).is_none());
    }
    for bad in [json!("x".repeat(501)), json!(3)] {
        let mut packet = input.clone();
        packet["texts"][1] = bad;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &packet).is_none());
    }
    input["review"]["render_days"] = json!(14);
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    input["review"]
        .as_object_mut()
        .unwrap()
        .remove("render_days");
    input["assemble"] = json!(true);
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
}

fn store_packet(records: Value) -> Value {
    let mut input = plan_payload(records);
    input["review"]["render_days"] = json!(14);
    input
}

fn store_row(id: &str, body: &str, source: &str, day: &str) -> Value {
    json!({"id":id,"status":"active","scope":"task","body":body,
        "source":source,"review_on":day})
}

fn stored(records: Value) -> Value {
    let result = MemoryConsolidation::store_report(&store_packet(records), &json!(0)).unwrap();
    result["report"].clone()
}

#[test]
fn assembled_plan_validates_conditions_without_opening_legacy_schema() {
    let mut input = plan_payload(json!([{"id":"a","body":"text","scope":"task",
        "source":"note","review":"2026-11-16","replaces":null,"status":"active",
        "applies_when":"연결","not_when":"offline"}]));
    input["review"]["render_days"] = json!(14);
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    input["assemble"] = json!(true);
    let result = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
    assert_eq!(result["report"]["expired"][0]["applies_when"], "연결");
    assert_eq!(result["report"]["expired"][0]["not_when"], "offline");
    input["records"][0]["not_when"] = json!(false);
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
}

#[test]
fn store_report_empty_scan_exposes_only_decision_buckets_and_counts() {
    let result = MemoryConsolidation::store_report(&store_packet(json!([])), &json!(2));
    assert_eq!(
        result,
        Some(json!({"report":{
            "today":"2026-11-16","within_days":14,"unreadable":2,
            "expired":[],"expiring":[],"unfinished_replacements":[],
            "duplicate_groups":[],"shared_source_groups":[]
        }}))
    );
}

#[test]
fn store_report_date_boundaries_keep_each_rows_own_conditions() {
    let mut expired = store_row("b", "Old", "one", "2026-11-16");
    expired["applies_when"] = json!("재연결");
    let mut soon = store_row("a", "Review", "two", "2026-11-30");
    soon["not_when"] = json!("offline");
    let report = stored(json!([
        soon,
        expired,
        store_row("c", "Later", "three", "2026-12-01")
    ]));
    assert_eq!(report["expired"].as_array().unwrap().len(), 1);
    assert_eq!(report["expired"][0]["applies_when"], "재연결");
    assert!(report["expired"][0].get("not_when").is_none());
    assert_eq!(
        report["expiring"],
        json!([{
            "id":"a","scope":"task","body":"Review","source":"two","review_on":"2026-11-30",
            "not_when":"offline","reason":"review date within 14 days; renew or retire ahead of time"
        }])
    );
}

#[test]
fn store_conditions_follow_selected_row_even_for_repeated_ids() {
    let mut first = store_row("a", "First", "one", "2026-11-16");
    first["applies_when"] = json!("first only");
    first["review"] = json!("unrelated");
    let mut last = store_row("a", "Second", "two", "2026-11-16");
    last["not_when"] = json!("second only");
    let report = stored(json!([first, last]));
    let entries = report["expired"].as_array().unwrap();
    assert_eq!(entries[0]["applies_when"], "first only");
    assert!(entries[0].get("not_when").is_none());
    assert_eq!(entries[0]["review_on"], "2026-11-16");
    let mut invalid = store_packet(json!([store_row("b", "Bad", "one", "2026-11-16")]));
    invalid["records"][0]["replaces"] = json!(false);
    assert!(MemoryConsolidation::store_report(&invalid, &json!(0)).is_none());
}

#[test]
fn store_report_zero_day_window_retains_due_today_only() {
    let mut packet = store_packet(json!([
        store_row("a", "Due", "one", "2026-11-16"),
        store_row("b", "Soon", "two", "2026-11-17")
    ]));
    packet["review"]["horizon"] = json!("2026-11-16");
    packet["review"]["render_days"] = json!(0);
    let result = MemoryConsolidation::store_report(&packet, &json!(0)).unwrap();
    assert_eq!(result["report"]["within_days"], 0);
    assert_eq!(result["report"]["expired"][0]["id"], "a");
    assert_eq!(result["report"]["expiring"], json!([]));
}

#[test]
fn store_report_legacy_statuses_are_sorted_and_retired_rows_excluded() {
    let mut rows = json!([
        store_row("z", "Late", "one", "2026-11-11"),
        store_row("x", "Late", "one", "2026-11-12"),
        store_row("a", "Early", "two", "2026-11-15")
    ]);
    rows[0]["status"] = json!("pending");
    rows[1]["status"] = json!("retired");
    rows[2]["status"] = json!("approved");
    let report = stored(rows);
    let expired = report["expired"].as_array().unwrap();
    assert_eq!(expired.len(), 2);
    assert_eq!(expired[0]["id"], "a");
    assert_eq!(expired[1]["id"], "z");
    assert_eq!(report["duplicate_groups"], json!([]));
    assert_eq!(report["shared_source_groups"], json!([]));
}

#[test]
fn store_report_scope_bridge_preserves_duplicate_members_by_id() {
    let mut rows = json!([
        store_row("c", "Same body", "one", "2027-01-01"),
        store_row("a", "Same body", "two", "2027-01-01"),
        store_row("b", "Same body", "three", "2027-01-01")
    ]);
    rows[0]["scope"] = json!("docs");
    rows[0]["not_when"] = json!("published");
    rows[1]["applies_when"] = json!("draft");
    rows[2]["scope"] = json!("all");
    let report = stored(rows);
    let group = &report["duplicate_groups"][0];
    assert_eq!(group["ids"], json!(["a", "b", "c"]));
    assert_eq!(group["records"][0]["applies_when"], "draft");
    assert!(group["records"][1].get("applies_when").is_none());
    assert_eq!(group["records"][2]["not_when"], "published");
    assert_eq!(report["shared_source_groups"], json!([]));
}

#[test]
fn store_report_shared_source_normalizes_keys_without_rewriting_citations() {
    let mut first = store_row("a", "Queue", "docs/design.md", "2027-01-01");
    first["not_when"] = json!("paused");
    let second = store_row("b", "Cancel", "DOCS/design.md ", "2027-01-01");
    let report = stored(json!([second, first]));
    let group = &report["shared_source_groups"][0];
    assert_eq!(group["ids"], json!(["a", "b"]));
    assert_eq!(group["records"][0]["not_when"], "paused");
    assert_eq!(group["records"][1]["source"], "DOCS/design.md ");
    assert!(group["records"][1].get("not_when").is_none());
    assert_eq!(report["duplicate_groups"], json!([]));
}

#[test]
fn store_report_unfinished_replacement_projects_only_predecessor_conditions() {
    let mut old = store_row("a", "Original", "one", "2027-01-01");
    old["applies_when"] = json!("legacy");
    let mut new = store_row("b", "Correction", "two", "2027-01-01");
    new["replaces"] = json!("a");
    new["not_when"] = json!("migrated");
    let report = stored(json!([new, old]));
    let finding = &report["unfinished_replacements"][0];
    assert_eq!(finding["id"], "a");
    assert_eq!(finding["replaced_by"], json!(["b"]));
    assert_eq!(finding["applies_when"], "legacy");
    assert!(finding.get("not_when").is_none());
    old["status"] = json!("retired");
    assert_eq!(
        stored(json!([old, new]))["unfinished_replacements"],
        json!([])
    );
}

#[test]
fn store_report_transport_omits_private_metadata_from_all_nested_views() {
    let mut row = store_row("b", "한글 \"quote\"", "source", "2026-11-16");
    row["digest"] = json!("internal-marker");
    row["analysis"] = json!({"inputs":"internal-marker"});
    row["source_files"] = json!([{"path":"internal-marker"}]);
    let mut other = row.clone();
    other["id"] = json!("a");
    other["replaces"] = json!("b");
    let report = stored(json!([row, other]));
    let text = serde_json::to_string(&report).unwrap();
    assert!(!text.contains("internal-marker"));
    let decoded: Value = serde_json::from_str(&text).unwrap();
    for key in [
        "expired",
        "duplicate_groups",
        "shared_source_groups",
        "unfinished_replacements",
    ] {
        assert!(!decoded[key].as_array().unwrap().is_empty());
    }
    assert_eq!(decoded["expired"][0]["body"], "한글 \"quote\"");
}

#[test]
fn store_report_rejects_incomplete_or_unrecognized_render_profiles() {
    let mut input = plan_payload(json!([]));
    assert!(MemoryConsolidation::store_report(&input, &json!(0)).is_none());
    input["review"]["render_days"] = json!(-1);
    assert!(MemoryConsolidation::store_report(&input, &json!(0)).is_none());
    let mut input = store_packet(json!([]));
    input["unicode"] = json!("unsupported");
    assert!(MemoryConsolidation::store_report(&input, &json!(0)).is_none());
}

#[test]
fn store_report_invalid_late_record_declines_without_partial_findings() {
    let input = store_packet(json!([
        store_row("a", "First", "source", "2026-11-16"),
        store_row("b", "Later", "source", "2026-02-29")
    ]));
    assert!(MemoryConsolidation::store_report(&input, &json!(1)).is_none());
}

#[test]
fn oversized_store_reuses_date_entries_in_both_group_buckets() {
    let rows = (0..260)
        .map(|i| {
            store_row(
                &format!("{i:016x}"),
                &"한".repeat(490),
                "guide",
                "2026-11-16",
            )
        })
        .collect();
    let mut input = store_packet(Value::Array(rows));
    input["records"][259]["replaces"] = json!("0000000000000000");
    input["records"][0]["not_when"] = json!("offline");
    for render in [false, true] {
        if render {
            input["render"] = json!(true);
        }
        let result = MemoryConsolidation::store_report(&input, &json!(2)).unwrap();
        assert!(MemoryJson::projection_fits(&result));
        let report = &result["linked_report"];
        assert_eq!(report["unreadable"], json!(2));
        assert_eq!(report["expired"][0]["not_when"], json!("offline"));
        assert_eq!(
            report["unfinished_replacements"][0]["replaced_by"],
            json!(["0000000000000103"])
        );
        for key in ["duplicate_groups", "shared_source_groups"] {
            let group = &report[key][0];
            assert_eq!(group["ids"].as_array().unwrap().len(), 260);
            assert_eq!(group["ids"], group["records"]);
        }
    }
    input["records"][0]["body"] = json!("x".repeat(1024 * 1024));
    assert!(MemoryConsolidation::store_report(&input, &json!(0)).is_none());
}

#[test]
fn stored_templates_preserve_dates_replacements_and_first_group_entries() {
    let rows = (0..640)
        .map(|i| {
            let mut row = store_row(
                &format!("{i:016x}"),
                &"한".repeat(490),
                "guide",
                "2026-11-16",
            );
            row["applies_when"] = json!("here");
            row["not_when"] = json!("later");
            row
        })
        .collect();
    let mut input = store_packet(Value::Array(rows));
    input["records"][638]["review_on"] = json!("2026-11-17");
    input["records"][639]["review_on"] = json!("2099-01-01");
    input["records"][639]["replaces"] = json!("0000000000000000");
    for render in [false, true] {
        if render {
            input["render"] = json!(true);
        }
        let reply = MemoryConsolidation::store_report(&input, &json!(2)).unwrap();
        assert!(MemoryJson::projection_fits(&reply));
        let templates = reply["templates"].as_array().unwrap();
        assert_eq!(templates.len(), 4);
        for fields in templates {
            assert_eq!(fields["applies_when"], "here");
            assert_eq!(fields["not_when"], "later");
            assert!(fields.get("id").is_none());
            assert!(fields.get("replaced_by").is_none());
        }
        assert_ne!(templates[0]["reason"], templates[2]["reason"]);
        assert!(templates[3].get("reason").is_none());
        let report = &reply["linked_report"];
        assert_eq!(report["unreadable"], 2);
        assert_eq!(report["expired"].as_array().unwrap().len(), 638);
        assert_eq!(report["expired"][0], json!(["0000000000000000", 0]));
        assert_eq!(report["expiring"][0], json!(["000000000000027e", 1]));
        assert_eq!(
            report["unfinished_replacements"][0],
            json!(["0000000000000000", 2, ["000000000000027f"]])
        );
        assert_eq!(
            report["duplicate_groups"][0]["records"][639],
            json!(["000000000000027f", 3])
        );
        assert_eq!(
            report["shared_source_groups"][0]["records"][639],
            "000000000000027f"
        );
    }
}

#[test]
fn oversized_members_refer_to_decisions_and_first_group_entries_in_order() {
    let rows = (0..20_000)
        .rev()
        .map(|i| store_row(&format!("{i:016x}"), "one", "guide", "2026-11-16"))
        .collect();
    let mut input = store_packet(Value::Array(rows));
    input["records"][0]["review_on"] = json!("2099-01-01");
    input["records"][0]["replaces"] = json!("0000000000000000");
    let reply = MemoryConsolidation::store_report(&input, &json!(3)).unwrap();
    assert!(MemoryJson::projection_fits(&reply));
    assert_eq!(reply["templates"]["member_slots"], true);
    let report = &reply["linked_report"];
    assert_eq!(report["expired"].as_array().unwrap().len(), 19_999);
    for key in ["duplicate_groups", "shared_source_groups"] {
        let group = &report[key][0];
        assert!(group.get("ids").is_none());
        assert_eq!(group["records"][0], 0);
        assert_eq!(group["records"][19_998], 19_998);
    }
    assert_eq!(
        report["duplicate_groups"][0]["records"][19_999],
        json!(["0000000000004e1f", 2])
    );
    assert_eq!(report["shared_source_groups"][0]["records"][19_999], 19_999);
    let mut invalid = json!({"expired":[["one",0]],"expiring":[],"unfinished_replacements":[],
        "duplicate_groups":[{"ids":["one","two"], "records":["one","two"]}], "shared_source_groups":[]});
    assert!(MemoryConsolidation::index_members(&mut invalid).is_none());
}

#[test]
fn distinct_decision_conditions_share_only_equal_texts() {
    let body = "한".repeat(490);
    let rows = (0..800)
        .map(|i| {
            let mut row = store_row(&format!("{i:016x}"), &body, "guide", "2026-11-16");
            row["applies_when"] = json!(format!("조건 {i}"));
            row
        })
        .collect();
    let mut input = store_packet(Value::Array(rows));
    input["records"][799]["replaces"] = json!("0000000000000000");
    let reply = MemoryConsolidation::store_report(&input, &json!(3)).unwrap();
    assert!(MemoryJson::projection_fits(&reply));
    let report = &reply["linked_report"];
    let table = &reply["templates"];
    let texts = table["texts"].as_array().unwrap();
    assert_eq!(
        texts
            .iter()
            .filter(|s| s.as_str() == Some(body.as_str()))
            .count(),
        1
    );
    assert_eq!(table["rows"].as_array().unwrap().len(), 801);
    for (i, entry) in report["expired"].as_array().unwrap().iter().enumerate() {
        let fields = &table["rows"][entry[1].as_u64().unwrap() as usize];
        assert_eq!(
            texts[fields["applies_when"].as_u64().unwrap() as usize],
            format!("조건 {i}")
        );
    }
    assert_eq!(
        report["unfinished_replacements"][0],
        json!(["0000000000000000", 800, ["000000000000031f"]])
    );
    assert_eq!(report["unreadable"], 3);
}

#[test]
fn oversized_index_reply_keeps_review_and_live_relation_positions() {
    let count = 22_000usize;
    let mut rows = vec![json!("retired")];
    rows.extend((0..count).rev().map(|i| {
        let link = i.checked_sub(1).map(|p| format!("{p:08x}"));
        json!([format!("{i:08x}"), 0, link, 0, 1])
    }));
    let mut packet = plan_payload(Value::Array(rows));
    packet["packed"] = json!(true);
    packet["profiles"] = json!([["active", "task", "2026-11-16"]]);
    packet["texts"] = json!(["one two", "Guide!"]);
    packet["entry_days"] = json!(14);
    assert!(MemoryJson::projection_fits(&packet));
    let reply = MemoryConsolidation::evaluate("report-text-groups", &packet).unwrap();
    assert!(MemoryJson::projection_fits(&reply));
    let cols = reply["positions"].as_array().unwrap();
    assert_eq!(cols.len(), 6);
    assert_eq!(cols[0], json!({"first":count, "last":1}));
    assert_eq!(cols[1], cols[0]);
    assert_eq!(cols[2], json!([]));
    assert_eq!(cols[3], json!([{"first":0, "last":count-1}]));
    assert_eq!(cols[4], cols[3]);
    let links = cols[5].as_array().unwrap();
    assert_eq!(links.len(), count - 1);
    for (i, link) in links.iter().enumerate() {
        assert_eq!(link, &json!([i, [i + 1]]));
    }
}

#[test]
fn positions_do_not_infer_adjacency_from_span_endpoints_or_merge_tied_links() {
    let live = json!([7, 6, 4, 5, 3, 2, 1, 0]);
    let plan = json!({"review":{"live":live,"expired":[],"expiring":[7,6]},
        "relations":{"duplicates":[[1,2]],"shared_sources":[],
            "findings":[{"index":0,"replacements":[4,5]}, {"index":1,"replacements":[4,5]}]}});
    assert_eq!(
        MemoryConsolidation::report_positions(plan, 8),
        Some(json!({"positions":[live,[],[7,6],[[1,2]],[],[[0,[4,5]],[1,[4,5]]]]}))
    );
}

#[test]
fn dense_links_preserve_forks_gaps_and_zero_and_reject_repeated_targets() {
    let mut pairs = json!([[0, [2, 3]], [2, [1]], [3, [0]]]);
    MemoryConsolidation::dense_targets(&mut pairs, 4).unwrap();
    assert_eq!(pairs, json!({"count":3,"targets":[[2,3],null,1,0]}));
    for mut invalid in [
        json!([[1, [2]], [1, [3]]]),
        json!([[3, [2]], [1, [0]]]),
        json!([[4, [1]]]),
        json!([[0, []]]),
    ] {
        assert!(MemoryConsolidation::dense_targets(&mut invalid, 4).is_none());
    }
}

#[test]
fn direct_relations_fit_without_review_columns_or_dropping_links() {
    let count = 68_000usize;
    let findings = (1..count)
        .map(|i| json!({"index":i,"replacements":[i-1]}))
        .collect::<Vec<_>>();
    let mut relations = json!({"duplicates":[], "shared_sources":[]});
    relations["findings"] = Value::Array(findings);
    let result = MemoryConsolidation::report_positions(relations, count).unwrap();
    assert!(MemoryJson::projection_fits(&result));
    let cols = result["positions"].as_array().unwrap();
    assert_eq!(cols.len(), 3);
    assert_eq!(cols[2]["count"], count - 1);
    let targets = cols[2]["targets"].as_array().unwrap();
    assert_eq!(targets.len(), count);
    assert!(targets[0].is_null());
    assert!(targets[1..].iter().enumerate().all(|(i, t)| t == &json!(i)));
}

#[test]
fn oversized_consolidation_preserves_both_index_spaces_without_partial_buckets() {
    let rows: Vec<_> = (0..260)
        .rev()
        .map(|i| {
            json!({"id":format!("{i:016x}"), "status":"active", "scope":"task",
                "body":"한".repeat(490), "source":"Guide!", "review":"2026-11-16",
                "replaces":null})
        })
        .collect();
    let mut input = plan_payload(Value::Array(rows));
    input["records"][0]["replaces"] = json!("0000000000000000");
    let compact = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
    assert_eq!(compact["review"]["expired"][0], 259);
    assert_eq!(
        compact["relations"]["findings"][0],
        json!({"index":0,"replacements":[259]})
    );
    assert!(MemoryJson::projection_fits(&compact));
    input["review"]["render_days"] = json!(14);
    for assemble in [false, true] {
        if assemble {
            input["assemble"] = json!(true);
            input["records"][0]["applies_when"] = json!("use here");
        }
        assert!(MemoryJson::projection_fits(&input));
        let result = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
        if !assemble {
            assert_eq!(result, compact);
            continue;
        }
        assert!(MemoryJson::projection_fits(&result));
        assert_eq!(result["review"], compact["review"]);
        assert_eq!(result["relations"], compact["relations"]);
        assert!(result.get("report").is_none());
        let linked = &result["linked_report"];
        assert_eq!(linked["expired"][259]["applies_when"], "use here");
        for key in ["duplicate_groups", "shared_source_groups"] {
            assert_eq!(linked[key][0]["records"], linked[key][0]["ids"]);
            assert_eq!(linked[key][0]["records"][0], "0000000000000000");
        }

        input["records"][0]["id"] = input["records"][1]["id"].clone();
        let tied = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
        assert!(tied.get("linked_report").is_none());
        assert_eq!(tied["review"]["live"].as_array().unwrap().len(), 260);
    }
}

#[test]
fn complete_report_plan_keeps_original_and_live_relative_indices_separate() {
    let input = plan_payload(json!([
        {"id":"b","status":"active","scope":"task","body":"same","source":"S",
         "review":"2026-11-16","replaces":"a"},
        {"id":"a","status":"pending","scope":"all","body":"same","source":"S",
         "review":"2026-11-15","replaces":null},
        {"id":"c","status":"approved","scope":"task","body":"other","source":"T",
         "review":"2026-11-17","replaces":null},
        {"id":"x","status":"retired","scope":"all","body":"same","source":"S",
         "review":"invalid","replaces":null},
        {"id":"a","status":"active","scope":"task","body":"same","source":"S",
         "review":"2099-01-01","replaces":null}
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({
            "review":{"live":[1,4,0,2],"expired":[0],"expiring":[2]},
            "relations":{"duplicates":[[0,1,2]],"shared_sources":[[0,1,2]],
                "findings":[{"index":0,"replacements":[2]},{"index":1,"replacements":[2]}]}
        }))
    );
}

#[test]
fn complete_report_renders_review_entries_only_when_requested() {
    let mut input = plan_payload(json!([
        {"id":"b","status":"active","scope":"task","body":"한글","source":"S1",
         "review":"2026-11-17","replaces":"a"},
        {"id":"a","status":"active","scope":"all","body":"한글","source":"S1",
         "review":"2026-11-16","replaces":null}
    ]));
    input["review"]["render_days"] = json!(14);
    let result = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
    for bucket in ["duplicate_groups", "shared_source_groups"] {
        let group = &result["group_entries"][bucket][0];
        assert_eq!(group["ids"], json!(["a", "b"]));
        assert_eq!(
            group["records"],
            json!([
                {"id":"a","scope":"all","body":"한글","source":"S1","review_on":"2026-11-16"},
                {"id":"b","scope":"task","body":"한글","source":"S1","review_on":"2026-11-17"}
            ])
        );
    }
    assert_eq!(
        result["replacement_entries"],
        json!([
            {"id":"a","scope":"all","body":"한글","source":"S1","review_on":"2026-11-16",
                "reason":"a live record replaces this one; `retire` it to finish the interrupted replacement",
                "replaced_by":["b"]}
        ])
    );
    assert_eq!(
        result["date_entries"],
        json!({
            "expired":[{"id":"a","scope":"all","body":"한글","source":"S1","review_on":"2026-11-16",
                "reason":"review date reached; recheck the source, then renew with `capture --replaces` and a new date, or `retire`"}],
        "expiring":[{"id":"b","scope":"task","body":"한글","source":"S1","review_on":"2026-11-17",
                "reason":"review date within 14 days; renew or retire ahead of time"}]
        })
    );
    for invalid in [json!(true), json!(-1), json!(null), json!("14")] {
        input["review"]["render_days"] = invalid;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    }
}

#[test]
fn complete_report_empty_shape_and_closed_calendar_are_preserved() {
    let mut input = plan_payload(json!([]));
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({
            "review":{"live":[],"expired":[],"expiring":[]},
            "relations":{"duplicates":[],"shared_sources":[],"findings":[]}
        }))
    );
    for review in [
        json!(null),
        json!({}),
        json!({"today":"2026-02-30","horizon":"2026-11-30","statuses":[]}),
        json!({"today":"2026-11-16","horizon":"2026-11-30","statuses":"active"}),
        json!({"today":"2026-11-16","horizon":"2026-11-30","statuses":[],"extra":true}),
    ] {
        input["review"] = review;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    }
}

#[test]
fn complete_report_declines_malformed_rows_without_partial_decisions() {
    let row = json!({"id":"a","status":"active","scope":"task","body":"same",
        "source":"S","review":"2026-11-16","replaces":null});
    for (key, value) in [
        ("source", Value::Null),
        ("status", json!(true)),
        ("replaces", json!(3)),
        ("review", json!("bad date")),
        ("extra", json!(true)),
    ] {
        let mut invalid = row.clone();
        invalid[key] = value;
        assert!(MemoryConsolidation::evaluate(
            "report-text-groups",
            &plan_payload(json!([row, invalid]))
        )
        .is_none());
    }
}

#[test]
fn report_relations_preserve_duplicate_ids_cycles_and_sorted_replacers() {
    let input = json!({"unicode":MemoryTerms::version(),"relations":true,"records":[
        {"id":"b","scope":"task","body":"X!","source":"Guide!","replaces":"a"},
        {"id":"a","scope":"all","body":"x","source":"guide","replaces":null},
        {"id":"a","scope":"review","body":"other","source":"else","replaces":"a"},
        {"id":"c","scope":"review","body":"x","source":"docs","replaces":"missing"}
    ]});
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({
            "duplicates":[[1,0,3]],"shared_sources":[[1,0]],
            "findings":[{"index":1,"replacements":[2,0]},{"index":2,"replacements":[2,0]}]
        }))
    );
}

#[test]
fn report_relations_keep_legacy_empty_shape_and_require_literal_opt_in() {
    let mut input = payload(json!([]));
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({"duplicates":[],"shared_sources":[]}))
    );
    input["relations"] = json!(true);
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({"duplicates":[],"shared_sources":[],"findings":[]}))
    );
    for flag in [json!(false), json!(1), json!("true"), Value::Null] {
        input["relations"] = flag;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    }
}

#[test]
fn report_relations_reject_invalid_links_without_partial_results() {
    for link in [json!(false), json!(3), json!([]), json!({})] {
        let input = json!({"unicode":MemoryTerms::version(),"relations":true,"records":[
            {"id":"b","scope":"task","body":"x","source":"s","replaces":"a"},
            {"id":"a","scope":"task","body":"x","source":"s","replaces":link}
        ]});
        assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    }
    let input = json!({"unicode":MemoryTerms::version(),"relations":true,
        "records":[{"id":"a","scope":"task","body":"x","source":"s"}]});
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
}

#[test]
fn report_groups_keep_independent_normalization_and_transitive_scope_rules() {
    let input = payload(json!([
        {"id":"c","scope":"review","body":"A b c d e f","source":"Docs!"},
        {"id":"a","scope":"task","body":"a b c d","source":"docs"},
        {"id":"b","scope":"all","body":"a b c d e","source":"Other"}
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({"duplicates":[[1,2,0]],"shared_sources":[[1,0]]}))
    );
}

#[test]
fn empty_report_groups_have_no_components() {
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &payload(json!([]))),
        Some(json!({"duplicates":[],"shared_sources":[]}))
    );
}

#[test]
fn report_groups_decline_closed_profile_errors_without_partial_output() {
    for row in [
        json!({"id":"a","scope":"task","body":"x","source":null}),
        json!({"id":"a","scope":false,"body":"x","source":"s"}),
        json!({"id":"a","scope":"task","body":3,"source":"s"}),
        json!({"scope":"task","body":"x","source":"s"}),
        json!({"id":"a","scope":"task","body":"x","source":"s","extra":1}),
    ] {
        assert!(MemoryConsolidation::evaluate(
            "report-text-groups",
            &payload(json!([
                {"id":"valid","scope":"task","body":"x","source":"s"}, row
            ]))
        )
        .is_none());
    }
    assert!(MemoryConsolidation::evaluate(
        "report-text-groups",
        &json!({"unicode":"unsupported","records":[]})
    )
    .is_none());
}

#[test]
fn raw_duplicate_normalization_keeps_python_lower_unicode_and_empty_rules() {
    for (left, right, matched) in [
        ("ΟΣ!", "ος", true),
        ("ABC_DEF, 한글\u{a0}é", "abc_def 한글 é", true),
        ("Straße", "STRASSE", false),
        ("e\u{301}", "é", false),
        ("İ", "i", true),
        ("!!!", "???", false),
        ("\u{1c}a\tb", "a b", true),
    ] {
        let input = payload(json!([{"id":"b","scope":"task","body":left},
            {"id":"a","scope":"task","body":right}]));
        let expected = if matched {
            json!({"groups":[[1,0]]})
        } else {
            json!({"groups":[]})
        };
        assert_eq!(
            MemoryConsolidation::evaluate("duplicate-text-groups", &input),
            Some(expected),
            "{left:?}"
        );
    }
}

#[test]
fn raw_source_normalization_groups_empty_values_and_preserves_duplicate_stability() {
    let input = payload(json!([{"id":"x","source":"ΟΣ!"},{"id":"a","source":"!!!"},
        {"id":"x","source":"ος"},{"id":"b","source":""}]));
    assert_eq!(
        MemoryConsolidation::evaluate("shared-source-text-groups", &input),
        Some(json!({"groups":[[1,3],[0,2]]}))
    );
}

#[test]
fn direct_report_groups_keep_source_and_body_normalization_separate() {
    let mut input = payload(json!([
        {"id":"z","scope":"task","body":"한글! text text","source":"A"},
        {"id":"a","scope":"all","body":"한글 TEXT","source":"B"},
        {"id":"b","scope":"review","body":"!!!","source":"A!"}
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(json!({"duplicates":[[1,0]],"shared_sources":[[2,0]]}))
    );
    input["records"][2]["source"] = Value::Null;
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
}

#[test]
fn raw_duplicate_groups_reuse_transitive_all_scope_bridges() {
    let input = payload(json!([{"id":"c","scope":"review","body":"A b c d e f"},
        {"id":"a","scope":"task","body":"a b c d"},{"id":"b","scope":"all","body":"a b c d e"}]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-text-groups", &input),
        Some(json!({"groups":[[1,2,0]]}))
    );
}

#[test]
fn raw_empty_and_closed_profiles_decline_invalid_types_without_partial_groups() {
    for operation in ["duplicate-text-groups", "shared-source-text-groups"] {
        assert_eq!(
            MemoryConsolidation::evaluate(operation, &payload(json!([]))),
            Some(json!({"groups":[]}))
        );
    }
    for record in [
        json!({"id":"a","scope":"task","body":1}),
        json!({"id":"a","scope":"task","body":"x","extra":true}),
    ] {
        assert!(
            MemoryConsolidation::evaluate("duplicate-text-groups", &payload(json!([record])))
                .is_none()
        );
    }
    assert!(MemoryConsolidation::evaluate(
        "shared-source-text-groups",
        &payload(json!([{"id":"a","source":null}]))
    )
    .is_none());
}

fn dup_row(id: &str, scope: &str, tokens: &[&str]) -> Value {
    json!({ "id": id, "scope": scope, "tokens": tokens })
}

fn src_row(id: &str, source: &str) -> Value {
    json!({ "id": id, "source": source })
}

fn payload(records: Value) -> Value {
    json!({ "unicode": MemoryTerms::version(), "records": records })
}

#[test]
fn first_shared_token_can_be_last_in_the_indexed_prefix() {
    let mut input = payload(json!([
        dup_row(
            "b",
            "all",
            &["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"]
        ),
        dup_row("a", "task", &["c", "d", "e", "f", "g", "h", "i", "j"]),
        dup_row("c", "task", &["a", "b", "x", "y", "z"]),
        dup_row("d", "task", &[])
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &input),
        Some(json!({"groups":[[1,0]]}))
    );
    input["records"][3]["tokens"] = json!(["x", false]);
    assert!(MemoryConsolidation::evaluate("duplicate-groups", &input).is_none());
}

#[test]
fn duplicate_groups_exact_threshold_and_empty_sets() {
    let at_threshold = payload(json!([
        dup_row("b", "task", &["w1", "w2", "w3", "w4"]),
        dup_row("a", "task", &["w1", "w2", "w3", "w4", "w5"]),
        dup_row("c", "task", &["w1", "w2", "w3", "x4"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &at_threshold),
        Some(json!({ "groups": [[1, 0]] }))
    );

    let below_threshold = payload(json!([
        dup_row("a", "task", &["w1", "w2", "w3"]),
        dup_row("b", "task", &["w1", "w2", "w3", "w4"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &below_threshold),
        Some(json!({ "groups": [] }))
    );

    let empty_sets = payload(json!([
        dup_row("a", "task", &[]),
        dup_row("b", "task", &[]),
        dup_row("c", "all", &[]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &empty_sets),
        Some(json!({ "groups": [] }))
    );

    let empty_string_tokens = payload(json!([
        dup_row("second", "task", &[""]),
        dup_row("first", "task", &[""]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &empty_string_tokens),
        Some(json!({ "groups": [[1, 0]] }))
    );
}

#[test]
fn duplicate_groups_transitive_chain_and_scope_bridging() {
    // Endpoints 0 and 1 have Jaccard 3/5 = 0.6 (< 0.8) and are compared before bridge 2.
    let chain = payload(json!([
        dup_row("end-b", "task", &["a", "b", "c", "d"]),
        dup_row("end-a", "task", &["b", "c", "d", "e"]),
        dup_row("bridge", "task", &["a", "b", "c", "d", "e"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &chain),
        Some(json!({ "groups": [[2, 1, 0]] }))
    );

    let disjoint = payload(json!([
        dup_row("a", "task", &["k1", "k2", "k3", "k4"]),
        dup_row("b", "review", &["k1", "k2", "k3", "k4"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &disjoint),
        Some(json!({ "groups": [] }))
    );

    let all_bridge = payload(json!([
        dup_row("t", "task", &["k1", "k2", "k3", "k4"]),
        dup_row("r", "review", &["k1", "k2", "k3", "k4"]),
        dup_row("g", "all", &["k1", "k2", "k3", "k4"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &all_bridge),
        Some(json!({ "groups": [[2, 1, 0]] }))
    );
}

#[test]
fn duplicate_tokens_duplicate_ids_unicode_order_and_tie_groups() {
    let dup_tokens = payload(json!([
        dup_row("a", "task", &["x", "x", "x", "x", "y"]),
        dup_row("b", "task", &["x", "z"]),
        dup_row("d", "review", &["p", "p", "q", "r", "s"]),
        dup_row("c", "review", &["p", "q", "r", "s", "t"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &dup_tokens),
        Some(json!({ "groups": [[3, 2]] }))
    );

    // Unicode scalar order puts U+E000 before U+10000 (unlike UTF-16 code units),
    // and equal IDs retain ascending input index order without deduplication.
    let unicode_and_equal_ids = payload(json!([
        dup_row("\u{10000}", "task", &["m1", "m2", "m3", "m4"]),
        dup_row("same", "task", &["m1", "m2", "m3", "m4"]),
        dup_row("\u{E000}", "task", &["m1", "m2", "m3", "m4"]),
        dup_row("same", "task", &["m1", "m2", "m3", "m4"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &unicode_and_equal_ids),
        Some(json!({ "groups": [[1, 3, 2, 0]] }))
    );

    // Component {0, 2, 3} ends up with root 2 (via (0,3) then (2,3)) while component {1, 4, 5}
    // has root 1; tied ID vectors must keep first-component occurrence order ([0, 2, 3] first).
    let tie_components = payload(json!([
        dup_row("c", "s1", &["a", "b", "c", "d"]),
        dup_row("c", "s2", &["x", "y", "z", "w"]),
        dup_row("a", "s1", &["b", "c", "d", "e"]),
        dup_row("b", "s1", &["a", "b", "c", "d", "e"]),
        dup_row("a", "s2", &["x", "y", "z", "w"]),
        dup_row("b", "s2", &["x", "y", "z", "w"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &tie_components),
        Some(json!({ "groups": [[2, 3, 0], [4, 5, 1]] }))
    );
}

#[test]
fn shared_source_groups_empty_sources_ties_and_lexicographic_order() {
    let shared = payload(json!([
        src_row("b", "z-first-source"),
        src_row("b", "a-second-source"),
        src_row("a", "a-second-source"),
        src_row("a", "z-first-source"),
        src_row("solo", "unique-source"),
        src_row("same", ""),
        src_row("same", ""),
        src_row("a", "prefix-short"),
        src_row("a", "prefix-long"),
        src_row("b", "prefix-long"),
        src_row("c", "prefix-long"),
        src_row("b", "prefix-short"),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("shared-source-groups", &shared),
        Some(json!({
            "groups": [
                [3, 0],
                [2, 1],
                [7, 11],
                [8, 9, 10],
                [5, 6]
            ]
        }))
    );

    // Exact source matching without extra normalization in Rust.
    let unnormalized = payload(json!([
        src_row("a", "Docs/Guide.md"),
        src_row("b", "docs/guide.md")
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("shared-source-groups", &unnormalized),
        Some(json!({ "groups": [] }))
    );
}

#[test]
fn empty_and_singleton_inputs_succeed_after_validation() {
    for op in ["duplicate-groups", "shared-source-groups"] {
        assert_eq!(
            MemoryConsolidation::evaluate(op, &payload(json!([]))),
            Some(json!({ "groups": [] }))
        );
    }
    assert_eq!(
        MemoryConsolidation::evaluate(
            "duplicate-groups",
            &payload(json!([dup_row("only", "task", &["a"])]))
        ),
        Some(json!({ "groups": [] }))
    );
    assert_eq!(
        MemoryConsolidation::evaluate(
            "shared-source-groups",
            &payload(json!([src_row("only", "")]))
        ),
        Some(json!({ "groups": [] }))
    );
}

#[test]
fn strict_schema_version_row_and_operation_validation_declines() {
    assert!(MemoryConsolidation::evaluate("unknown-op", &payload(json!([]))).is_none());
    assert!(MemoryConsolidation::evaluate("duplicate-groups", &json!([])).is_none());
    assert!(MemoryConsolidation::evaluate(
        "duplicate-groups",
        &json!({ "unicode": "0.0.0", "records": [] })
    )
    .is_none());
    assert!(MemoryConsolidation::evaluate(
        "duplicate-groups",
        &json!({ "unicode": MemoryTerms::version() })
    )
    .is_none());
    assert!(MemoryConsolidation::evaluate(
        "duplicate-groups",
        &json!({ "unicode": MemoryTerms::version(), "records": [], "extra": true })
    )
    .is_none());
    assert!(MemoryConsolidation::evaluate(
        "duplicate-groups",
        &json!({ "unicode": MemoryTerms::version(), "records": {} })
    )
    .is_none());

    // Singleton malformed rows must still decline to None before producing {"groups": []}.
    for bad_dup in [
        json!("not-an-object"),
        json!({ "id": "a", "source": "s" }),
        json!({ "id": "a", "scope": "task" }),
        json!({ "id": "a", "scope": "task", "tokens": [], "extra": 1 }),
        json!({ "id": "a", "scope": "task", "wrong": [] }),
        json!({ "id": 1, "scope": "task", "tokens": [] }),
        json!({ "id": "a", "scope": null, "tokens": [] }),
        json!({ "id": "a", "scope": "task", "tokens": "not-array" }),
        json!({ "id": "a", "scope": "task", "tokens": ["ok", 2] }),
    ] {
        assert!(
            MemoryConsolidation::evaluate("duplicate-groups", &payload(json!([bad_dup]))).is_none()
        );
    }

    for bad_src in [
        json!(123),
        json!({ "id": "a", "scope": "task", "tokens": [] }),
        json!({ "id": "a" }),
        json!({ "id": "a", "source": "s", "extra": "x" }),
        json!({ "id": "a", "wrong": "s" }),
        json!({ "id": null, "source": "s" }),
        json!({ "id": "a", "source": ["s"] }),
    ] {
        assert!(
            MemoryConsolidation::evaluate("shared-source-groups", &payload(json!([bad_src])))
                .is_none()
        );
    }

    // Later malformed row after valid row also declines.
    let mixed = payload(json!([
        dup_row("ok", "task", &["a"]),
        { "id": "bad", "scope": "task", "tokens": [null] }
    ]));
    assert!(MemoryConsolidation::evaluate("duplicate-groups", &mixed).is_none());
}

#[test]
fn pinned_leap_day_report_crosses_month_and_declines_invalid_dates() {
    let mut input = store_packet(json!([
        store_row("a", "before", "x", "2024-02-28"),
        store_row("b", "after", "y", "2024-03-01")
    ]));
    input["review"]["today"] = json!("2024-02-29");
    input["review"]["horizon"] = json!("2024-03-01");
    input["review"]["render_days"] = json!(1);
    let output = MemoryConsolidation::store_report(&input, &json!(0)).unwrap();
    assert_eq!(output["report"]["expired"][0]["id"], "a");
    assert_eq!(output["report"]["expiring"][0]["id"], "b");
    input["review"]["today"] = json!("2023-02-29");
    assert!(MemoryConsolidation::store_report(&input, &json!(0)).is_none());
}

#[test]
fn rendered_report_uses_sorted_command_json_and_declines_false_flag() {
    let mut input = store_packet(json!([]));
    input["render"] = json!(true);
    let result = MemoryConsolidation::store_report(&input, &json!(2)).unwrap();
    assert_eq!(
        result["text"],
        concat!(
            r#"{"duplicate_groups": [], "expired": [], "expiring": [], "shared_source_groups": [], "#,
            r#""today": "2026-11-16", "unfinished_replacements": [], "unreadable": 2, "within_days": 14}"#
        )
    );
    input["render"] = json!(false);
    assert!(MemoryConsolidation::store_report(&input, &json!(2)).is_none());
}

#[test]
fn library_report_preserves_python_insertion_order_before_cli_sorting() {
    let mut old = store_row("a", "First", "one", "2026-11-01");
    old["not_when"] = json!("offline");
    old["applies_when"] = json!("connected");
    let mut new = store_row("b", "Second", "two", "2027-01-01");
    new["replaces"] = json!("a");
    let report = stored(json!([old, new]));
    fn keys(value: &Value) -> Vec<&str> {
        value
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect()
    }
    assert_eq!(
        keys(&report),
        [
            "today",
            "within_days",
            "expired",
            "expiring",
            "duplicate_groups",
            "shared_source_groups",
            "unfinished_replacements",
            "unreadable"
        ]
    );
    let mut expected = vec![
        "id",
        "scope",
        "body",
        "source",
        "review_on",
        "applies_when",
        "not_when",
        "reason",
    ];
    assert_eq!(keys(&report["expired"][0]), expected);
    expected.push("replaced_by");
    assert_eq!(keys(&report["unfinished_replacements"][0]), expected);
    assert!(report["expired"][0].get("replaced_by").is_none());
}

#[test]
fn assembled_plan_moves_buckets_without_duplicating_report_rows() {
    let mut packet = store_packet(json!([{
        "id":"a","scope":"task","status":"active","body":"first","source":"one",
        "review":"2026-11-16","replaces":null
    }]));
    packet["assemble"] = json!(true);
    let result = MemoryConsolidation::evaluate("report-text-groups", &packet).unwrap();
    assert_eq!(result.as_object().unwrap().len(), 3);
    assert_eq!(result["report"]["expired"][0]["id"], "a");
    assert_eq!(result["review"]["expired"], json!([0]));
    assert!(result.get("date_entries").is_none());
    packet["assemble"] = json!(false);
    assert!(MemoryConsolidation::evaluate("report-text-groups", &packet).is_none());
}

#[test]
fn duplicate_member_order_is_stable_for_equal_ids() {
    let input = payload(json!([
        dup_row("b", "task", &["one", "two"]),
        dup_row("a", "task", &["one", "two"]),
        dup_row("a", "task", &["one", "two"]),
    ]));
    assert_eq!(
        MemoryConsolidation::evaluate("duplicate-groups", &input),
        Some(json!({"groups":[[1,2,0]]}))
    );
}

#[test]
fn sparse_report_preserves_live_positions_and_requires_selected_fields() {
    let mut input = plan_payload(json!([
        {"id":"x","status":"retired"},
        {"id":"a","status":"active","scope":"task","body":"same","source":"S",
         "review":"2026-11-16","replaces":null}
    ]));
    let result = MemoryConsolidation::evaluate("report-text-groups", &input).unwrap();
    assert_eq!(result["review"]["live"], json!([1]));
    assert_eq!(result["review"]["expired"], json!([1]));
    input["records"][0] = json!({"status":"retired"});
    assert_eq!(
        MemoryConsolidation::evaluate("report-text-groups", &input),
        Some(result)
    );
    input["records"][0] = json!({"status":"active"});
    assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    for row in [
        json!({"id":"x","status":"active"}),
        json!({"id":"x","status":false}),
        json!({"id":"x","status":"retired","source":"unexpected"}),
    ] {
        input["records"][0] = row;
        assert!(MemoryConsolidation::evaluate("report-text-groups", &input).is_none());
    }
}
