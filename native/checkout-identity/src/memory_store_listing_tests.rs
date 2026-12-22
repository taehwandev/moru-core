//! owner: memory CLI listing parity; allowed imports: store profiles, Unicode contract, JSON;
//! forbidden imports: stores, writes, Git, providers; callers/tests: MemoryProcess listing tests;
//! verification: project memory, applicability, history and source-batch Python oracles.
use super::listing;
use crate::memory_terms::MemoryTerms;
use serde_json::{json, Value};

#[test]
fn typed_store_positions_preserve_duplicate_order_and_closed_requests() {
    let mut packet = query(json!([row("a", "first"), row("a", "second")]), "second");
    packet.as_object_mut().unwrap().remove("render");
    let pairs = listing("store-recall", packet.clone()).unwrap();
    assert_eq!(
        pairs["items"],
        json!([[row("a", "first"), {}], [row("a", "second"), {}]])
    );
    packet["raw"] = json!(true);
    assert_eq!(
        listing("store-recall", packet.clone()).unwrap()["items"],
        packet["records"]
    );
    packet["extra"] = Value::Null;
    assert!(listing("store-recall", packet.clone()).is_none());
    packet.as_object_mut().unwrap().remove("extra");
    packet["unicode"] = json!("wrong");
    assert!(listing("store-recall", packet).is_none());
}

fn row(id: &str, body: &str) -> Value {
    json!({"id":id, "body":body, "source":"note", "scope":"task",
        "status":"active", "review_on":"2027-01-01"})
}

fn query(records: Value, context: &str) -> Value {
    json!({"unicode":MemoryTerms::version(), "today":"2026-10-01", "scope":"task",
        "records":records, "context":context, "render":true})
}

fn chain(records: Value, start: &str) -> Value {
    json!({"unicode":MemoryTerms::version(), "record_id":start, "records":records,
        "fields":["id","status","body","source","created_at","retired_at",
            "replaces","applies_when","not_when"], "render":true})
}

fn rendered(operation: &str, input: Value) -> Value {
    let result = listing(operation, input).unwrap();
    serde_json::from_str(result["text"].as_str().unwrap()).unwrap()
}

#[test]
fn history_projects_only_selected_rows_and_checks_all_links() {
    let records = json!([
        {"id":"a","body":"obsolete"},
        {"id":"b","replaces":"a","private":true},
        {"id":"a","body":"latest","hidden":null},
        {"id":"other"}
    ]);
    let mut input = chain(records, "a");
    assert_eq!(
        rendered("store-history", input.clone()),
        json!([{"id":"b","replaces":"a"},{"id":"a","body":"latest"}])
    );
    input["records"][3]["replaced_by"] = json!(false);
    assert!(listing("store-history", input.clone()).is_none());
    input["records"][3]["replaced_by"] = Value::Null;
    input["fields"] = json!(["id", "id"]);
    assert!(listing("store-history", input).is_none());
}

#[test]
fn owned_history_moves_selected_text_after_resolving_cycles() {
    let mut input = chain(
        json!([
            {"id":"a","body":"old","replaces":"b","private":"never"},
            {"id":"b","body":"한글","replaces":"a","retired_at":null,"private":"never"}
        ]),
        "a",
    );
    input.as_object_mut().unwrap().remove("render");
    let ptr = input["records"][1]["body"].as_str().unwrap().as_ptr();
    let output = listing("store-history", input).unwrap();
    assert_eq!(output["items"][0]["body"].as_str().unwrap().as_ptr(), ptr);
    assert_eq!(
        output["items"],
        json!([
            {"id":"b","body":"한글","retired_at":null,"replaces":"a"},
            {"id":"a","body":"old","replaces":"b"}
        ])
    );
    let mut invalid = chain(json!([{"id":"a","body":"x"}]), "a");
    invalid["fields"] = json!(["body", "body"]);
    assert!(listing("store-history", invalid).is_none());
}

#[test]
fn owned_selection_moves_each_ranked_position_once_even_for_duplicate_ids() {
    let records = json!([row("a", "first"), row("a", "second")]);
    let payload = query(records.clone(), "");
    let result = super::shortlist(payload.clone(), &[1, 0]).unwrap();
    assert_eq!(result["items"], json!([records[1], records[0]]));
    for invalid in [vec![0, 0], vec![2], vec![usize::MAX]] {
        assert!(super::shortlist(payload.clone(), &invalid).is_none());
    }
}

#[test]
fn recall_emits_sorted_python_json_with_unicode_and_nested_metadata() {
    let mut record = row("a", "한글 \"quote\" \\ 🚀");
    record["extra"] = json!({"z": false, "a":[null, 1]});
    let result = listing("store-recall", query(json!([record]), "")).unwrap();
    assert_eq!(
        result["text"],
        concat!(
            r#"[{"body": "한글 \"quote\" \\ 🚀", "extra": {"a": [null, 1], "z": false}, "#,
            r#""id": "a", "review_on": "2027-01-01", "scope": "task", "source": "note", "status": "active"}]"#
        )
    );
}

#[test]
fn recall_replaces_stale_previous_field_and_clips_by_character() {
    let old = row("old", &"한".repeat(161));
    let mut new = row("new", "corrected");
    new["replaces"] = json!("old");
    new["previously"] = json!("stale");
    let result = rendered("store-recall", query(json!([old, new]), ""));
    assert_eq!(result.as_array().unwrap().len(), 1);
    assert_eq!(result[0]["id"], "new");
    assert_eq!(
        result[0]["previously"],
        json!(format!("{}…", "한".repeat(159)))
    );
}

#[test]
fn retired_successor_does_not_resurrect_superseded_advice() {
    let mut new = row("new", "correction");
    new["replaces"] = json!("old");
    new["status"] = json!("retired");
    let input = query(json!([row("old", "legacy_fuse"), new]), "legacy_fuse");
    assert_eq!(listing("store-recall", input), Some(json!({"text":"[]"})));
}

#[test]
fn only_positive_condition_terms_can_retrieve_a_lesson() {
    let mut record = row("a", "inspect producer");
    record["applies_when"] = json!("duplicate delivery");
    record["not_when"] = json!("billing invoices");
    let records = json!([record]);
    let miss = query(records.clone(), "billing invoices");
    assert_eq!(rendered("store-recall", miss), json!([]));
    let found = rendered("store-recall", query(records, "duplicate delivery"));
    assert_eq!(found[0]["not_when"], "billing invoices");
}

#[test]
fn mixed_sources_preserve_all_pairs_for_ordered_python_verification() {
    let mut sourced = row("b", "billing");
    sourced["source_files"] = json!([{"path":"check.py", "blob":"a".repeat(40)}]);
    let plain = row("a", "reconnect");
    let records = json!([sourced, plain]);
    let result = listing("store-recall", query(records.clone(), "")).unwrap();
    assert_eq!(result, json!({"items":[[plain,{}],[sourced,{}]]}));
    let found = rendered("store-recall", query(records, "reconnect"));
    assert_eq!(found, json!([plain]));
}

#[test]
fn overflow_shares_ordered_source_lists_without_interleaving_stored_keys() {
    let files = json!([{"path":vec!["문".repeat(58); 4].join("/"),"blob":"a".repeat(40)},
                       {"path":"b","blob":"b".repeat(64)}]);
    let mut pairs = Vec::new();
    for i in 0..1500 {
        let mut item = row(&format!("{i:016x}"), "한글");
        item["source_files"] = files.clone();
        if i % 2 == 1 {
            item["source_files"][0]["blob"] = json!("c".repeat(40));
        }
        pairs.push(json!([item, {"previously":"prior"}]));
    }
    pairs.push(json!([row("plain", "ready"), {}]));
    assert!(super::source_packet(&pairs, false).is_none());
    let reply = super::source_rows(&pairs).unwrap();
    assert!(super::MemoryJson::projection_fits(&reply));
    assert_eq!(reply["source_groups"].as_array().unwrap().len(), 2);
    assert_eq!(reply["source_groups"][0], files);
    assert_eq!(reply["source_groups"][1], pairs[1][0]["source_files"]);
    assert_eq!(reply["source_slots"][1499], 1);
    assert_eq!(reply["source_slots"][1500], Value::Null);
    let row = reply["source_rows"][1499][0].as_str().unwrap();
    assert!(row.contains("prior"));
    assert!(!row.contains("source_files"));
    pairs[1499][0]["source_label"] = json!("retain key order");
    assert!(super::source_rows(&pairs).is_none());
}

#[test]
fn rendered_evidence_slots_preserve_order_expected_hash_and_per_row_state() {
    let a = json!({"path":"a","blob":"a".repeat(40)});
    let b = json!({"path":"b","blob":"b".repeat(64)});
    let changed = json!({"path":"a","blob":"c".repeat(40)});
    let mut pairs = Vec::new();
    for (i, files) in [
        json!([a, b]),
        json!([b, a]),
        Value::Null,
        json!([changed, b]),
        json!([a, b]),
    ]
    .into_iter()
    .enumerate()
    {
        let mut record = row(&i.to_string(), "entry");
        if !files.is_null() {
            record["source_files"] = files;
        }
        if i == 4 {
            record["status"] = json!("pending");
        }
        pairs.push(json!([record, {}]));
    }
    let reply = super::source_rows(&pairs).unwrap();
    assert_eq!(reply["source_slots"], json!([0, 1, null, 2, 0]));
    assert_eq!(reply["source_rows"][4][1], "pending");
    assert!(super::source_rows(&pairs[..4])
        .unwrap()
        .get("source_slots")
        .is_none());
}

#[test]
fn prepared_source_rows_leave_only_status_fields_for_the_workspace() {
    let mut plain = row("a", "한글");
    plain["extra"] = json!({"z":[true,3],"a":null});
    let mut sourced = row("b", "new");
    sourced["status"] = json!("pending");
    sourced["source_files"] = json!([{"path":"guide.md","blob":"a".repeat(40)}]);
    sourced["replaces"] = json!("old");
    sourced["previously"] = json!("stale");
    let old = row("old", &"한".repeat(161));
    let mut input = query(json!([plain, sourced, old]), "");
    input["prepare_sources"] = json!(true);
    let result = listing("store-recall", input.clone()).unwrap();
    let rows = result["source_rows"].as_array().unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(
        rows[0],
        json!([super::MemoryJson::command_output(&plain).unwrap(), null])
    );
    sourced.as_object_mut().unwrap().remove("status");
    sourced["previously"] = json!(format!("{}…", "한".repeat(159)));
    assert_eq!(
        rows[1],
        json!([
            super::MemoryJson::command_output(&sourced).unwrap(),
            "pending"
        ])
    );
    for (key, value) in [
        ("warning", json!("stored")),
        ("source_status", json!("stale")),
        ("tags", json!([])),
        ("extra", json!(1.5)),
        ("extra", json!("\\".repeat(270_000))),
    ] {
        let mut unsupported = input.clone();
        unsupported["records"][1][key] = value.clone();
        let fallback = listing("store-recall", unsupported).unwrap();
        assert_eq!(fallback["items"][1][0][key], value);
        assert_eq!(fallback["items"][1][1]["previously"], sourced["previously"]);
    }
    input["prepare_sources"] = json!(false);
    assert!(listing("store-recall", input.clone()).is_none());
    input["prepare_sources"] = json!(true);
    input.as_object_mut().unwrap().remove("render");
    assert!(listing("store-recall", input).is_none());
}

#[test]
fn listing_budget_includes_separators_escapes_and_previous_text() {
    let mut rows = json!([{"id":"a","body":"한\n\""},{"id":"b","previously":"old","body":""}]);
    let original = super::MemoryJson::command_output(&rows).unwrap();
    let bytes = serde_json::to_vec(&original).unwrap().len() - 2;
    for extra in [0, 1] {
        rows[1]["body"] = json!("x".repeat(1024 * 1024 - 64 - bytes + extra));
        let pairs = json!([[rows[0],{}],[{"id":"b","body":rows[1]["body"]},{"previously":"old"}]]);
        let expected = if extra == 0 {
            super::MemoryJson::command_output(&rows)
        } else {
            None
        };
        assert_eq!(super::command_text("store-history", &rows), expected);
        assert_eq!(super::command_text("store-recall", &pairs), expected);
    }
}

#[test]
fn unsupported_float_and_large_escaped_outputs_reuse_original_pairs() {
    for metadata in [json!(1.25), json!("\\".repeat(270_000))] {
        let mut record = row("a", "text");
        record["metadata"] = metadata;
        let result = listing("store-recall", query(json!([record]), "")).unwrap();
        assert_eq!(result, json!({"items":[[record,{}]]}));
    }
}

#[test]
fn history_from_any_member_preserves_conditions_and_hides_internal_fields() {
    let mut old = row("a", "first");
    old["status"] = json!("retired");
    old["replaced_by"] = json!("b");
    let mut new = row("b", "next");
    new["replaces"] = json!("a");
    new["applies_when"] = json!("delay");
    new["not_when"] = json!("offline");
    new["digest"] = json!("private");
    for start in ["a", "b"] {
        let history = rendered("store-history", chain(json!([old, new]), start));
        assert_eq!(
            history,
            json!([
                {"id":"b","status":"active","body":"next","source":"note",
                 "replaces":"a","applies_when":"delay","not_when":"offline"},
                {"id":"a","status":"retired","body":"first","source":"note"}
            ])
        );
    }
}

#[test]
fn history_follows_durable_successor_until_an_explicit_dangling_link() {
    let mut records = json!([{"id":"a"},{"id":"b","replaces":"a"},{"id":"c","replaces":"b"}]);
    let all = rendered("store-history", chain(records.clone(), "a"));
    assert_eq!(all, json!([records[2], records[1], records[0]]));
    records[1]["replaced_by"] = json!("missing");
    let broken = rendered("store-history", chain(records, "a"));
    assert_eq!(broken, json!([{"id":"b","replaces":"a"},{"id":"a"}]));
}

#[test]
fn history_caps_the_newest_twenty_and_terminates_cycles() {
    let rows: Vec<_> = (1..=22)
        .map(|n| {
            json!({
                "id":n.to_string(), "replaces":(n-1).to_string()
            })
        })
        .collect();
    let records = rendered("store-history", chain(json!(rows), "1"));
    assert_eq!(records.as_array().unwrap().len(), 20);
    assert_eq!(records[0]["id"], "22");
    assert_eq!(records[19]["id"], "3");
    let cycle = json!([{"id":"a","replaces":"b"},{"id":"b","replaces":"a"}]);
    let history = rendered("store-history", chain(cycle, "a"));
    assert_eq!(history.as_array().unwrap().len(), 2);
}

#[test]
fn history_keeps_legacy_items_and_declines_invalid_render_flags_or_missing_ids() {
    let mut input = chain(json!([{"id":"a"}]), "a");
    input.as_object_mut().unwrap().remove("render");
    assert_eq!(
        listing("store-history", input.clone()),
        Some(json!({"items":[{"id":"a"}]}))
    );
    input["render"] = json!(1);
    assert!(listing("store-history", input).is_none());
    assert!(listing("store-history", chain(json!([]), "missing")).is_none());
}

#[test]
fn raw_recall_preserves_selected_rows_without_cli_projection() {
    let old = row("old", "earlier");
    let mut new = row("new", "updated");
    new["replaces"] = json!("old");
    let mut input = query(json!([old, new]), "");
    input["raw"] = json!(true);
    assert!(listing("store-recall", input.clone()).is_none());
    input.as_object_mut().unwrap().remove("render");
    assert_eq!(
        listing("store-recall", input.clone()),
        Some(json!({"items":[new]}))
    );
    input["raw"] = json!(false);
    assert!(listing("store-recall", input).is_none());
}

#[test]
fn history_render_and_items_share_the_same_bounded_projection() {
    let mut records = Vec::new();
    for i in 0..21 {
        let mut record = row(&i.to_string(), "item");
        record["digest"] = json!("hidden");
        if i > 0 {
            record["replaces"] = json!((i - 1).to_string());
        }
        records.push(record);
    }
    let mut input = chain(json!(records), "0");
    let rows = rendered("store-history", input.clone());
    assert_eq!(rows.as_array().unwrap().len(), 20);
    assert_eq!(rows[19]["id"], "1");
    assert!(rows[0].get("digest").is_none());
    input.as_object_mut().unwrap().remove("render");
    assert_eq!(listing("store-history", input), Some(json!({"items":rows})));
}

#[test]
fn library_history_projects_only_public_fields_and_declines_absent_start() {
    let mut record = row("a", "first");
    record["digest"] = json!("internal");
    let mut input = chain(json!([record]), "a");
    input.as_object_mut().unwrap().remove("render");
    assert_eq!(
        listing("store-history", input.clone()),
        Some(json!({"items":[{"id":"a","status":"active","body":"first","source":"note"}]}))
    );
    input["record_id"] = json!("missing");
    assert!(listing("store-history", input).is_none());
}

#[test]
fn store_context_keeps_budgets_and_declines_source_checks() {
    let mut input = query(json!([row("a", "한글")]), "");
    input["limits"] = json!({"items":1,"chars":512,"previous":160});
    let lines = listing("store-context", input.clone()).unwrap();
    assert_eq!(
        lines["lines"][0],
        r#"- {"id": "a", "body": "한글", "source": "note", "review_on": "2027-01-01"}"#
    );
    input["limits"]["chars"] = json!(1);
    assert_eq!(
        listing("store-context", input.clone()),
        Some(json!({"lines":[]}))
    );
    input["records"][0]["source_files"] = json!([{"path":"a"}]);
    assert!(listing("store-context", input).is_none());
}

#[test]
fn whitespace_listing_checks_fields_and_keeps_scope_date_and_duplicate_order() {
    let mut general = row("a", "global");
    general["scope"] = json!("all");
    let mut earlier = row("z", "earlier");
    earlier["review_on"] = json!("2026-12-01");
    let mut input = query(
        json!([general, row("b", "first"), earlier, row("b", "second")]),
        " \u{1c}\u{3000}",
    );
    input.as_object_mut().unwrap().remove("render");
    input["raw"] = json!(true);
    let result = listing("store-recall", input.clone()).unwrap();
    let bodies: Vec<_> = result["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["body"].as_str().unwrap())
        .collect();
    assert_eq!(bodies, ["earlier", "first", "second", "global"]);
    input["context"] = json!("!!!");
    assert_eq!(
        listing("store-recall", input.clone()),
        Some(json!({"items":[]}))
    );
    input["context"] = json!("");
    input["records"][1]["source_files"] = json!([{"path":false}]);
    assert!(listing("store-recall", input).is_none());
}
