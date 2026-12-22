use super::*;

#[test]
fn field_ranges_check_hidden_rows_and_resolve_only_requested_membership() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "width":1,"columns":"210110003002","fields":[268,99,10,11,12,0,9999999999u64],
        "schemas":{"ranges":true,"rows":[[0,1,10,12],[10,11,268,10000000000u64],[11,12]]}});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2,6],[2,3,5]]}))
    );
    for bad in [
        json!([]),
        json!([1]),
        json!([3, 3]),
        json!([3, 2]),
        json!([1, 4, 3, 6]),
        json!([1, 4, 4, 6]),
        json!([-1, 3]),
        json!([true, 3]),
        json!(null),
    ] {
        let mut invalid = packet.clone();
        invalid["schemas"]["rows"][2] = bad;
        assert!(run(&invalid).is_none());
    }
    for bad in [json!(false), json!(1), json!(null)] {
        let mut invalid = packet.clone();
        invalid["schemas"]["ranges"] = bad;
        assert!(run(&invalid).is_none());
    }
    packet["columns"] = json!("210110013002");
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2,6],[0,2,6]]}))
    );
    packet["fields"][0] = json!(10);
    assert!(run(&packet).is_none());
}

#[test]
fn common_keys_are_projected_once_per_selected_schema_and_checked_on_hidden_rows() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "width":1,"columns":"210110003002","fields":[268,99,10,11],
        "schemas":{"common":[10,77],"rows":[[11],[268],[]]}});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2],[2,3]]}))
    );
    for (path, bad) in [
        ("/schemas/common", json!([])),
        ("/schemas/common", json!([10, 10])),
        ("/schemas/common/1", json!("77")),
        ("/schemas/rows/2", json!([77])),
        ("/schemas/rows/2", json!([12, 12])),
        ("/schemas/rows/2", json!([false])),
        ("/fields/0", json!(10)),
        ("/columns", json!("210110003003")),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet["columns"] = json!("210110013002");
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2],[0,2]]}))
    );
}

#[test]
fn sparse_binary_schemas_validate_hidden_keys_and_share_selected_rows() {
    // Big-endian field codes [10, 11], [10, 268], [10]. Row 3 is disconnected.
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "width":1,"columns":"210110003002","fields":[268,99,10,11],
        "schemas":{"width":2,"rows":["AAoACw","AAoBDA","AAo"]}});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2],[2,3]]}))
    );
    for (path, bad) in [
        ("/schemas/width", json!(0)),
        ("/schemas/width", json!(9)),
        ("/schemas/width", json!(true)),
        ("/schemas/rows/0", json!("AAoACg")),
        ("/schemas/rows/2", json!("AAoACg")),
        ("/schemas/rows/2", json!("AA")),
        ("/schemas/rows/2", json!("")),
        ("/schemas/rows/2", json!("AAp")),
        ("/schemas/rows/2", json!([10])),
        ("/fields/0", json!(10)),
        ("/columns", json!("210110003003")),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet["columns"] = json!("210110013002");
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2],[0,2]]}))
    );
}

#[test]
fn dense_schema_masks_validate_hidden_rows_and_project_in_requested_order() {
    // Rows 2 and 1 are connected, row 3 is outside the selected chain.
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "width":1,"columns":"210110003002",
        "fields":[12,99,10,11],"schemas":{"keys":[10,11,12],"masks":[3,5,1]}});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0,2],[2,3]]}))
    );
    for (path, bad) in [
        ("/schemas/keys/2", json!(11)),
        ("/schemas/keys/0", json!(false)),
        ("/schemas/masks/2", json!(8)),
        ("/schemas/masks/2", json!(0)),
        ("/schemas/masks/2", json!(-1)),
        ("/schemas/masks/1", json!(1)),
        ("/fields/0", json!(99)),
        ("/columns", json!("210110003003")),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
    packet["fields"] = json!([63, 62, 0]);
    packet["schemas"] = json!({"keys":(0..64).collect::<Vec<_>>(),
        "masks":[1, 1u64 << 63, u64::MAX]});
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0],[2]]}))
    );
    packet["schemas"]["keys"]
        .as_array_mut()
        .unwrap()
        .push(json!(64));
    assert!(run(&packet).is_none());
}

#[test]
fn reciprocal_targets_preserve_forks_explicit_overrides_and_schema_order() {
    // Rows one and three both replace two, but only one has a reciprocal link.
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":2,
        "binary":true,"bits":true,"positional":true,"width":[0,3,1,1],"columns":"CwAJ",
        "fields":[10,11],"schemas":[[11],[10]],"forward":[[1,4]]});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0],[1]]}))
    );
    packet["columns"] = json!("CQAJ");
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[2,1],"fields":[[0],[1]]}))
    );
    packet["forward"] = json!([[2, 4]]);
    assert_eq!(run(&packet), Some(json!({"indices":[1],"fields":[[1]]})));
    packet["columns"] = json!("CwAJ");
    packet["forward"] = json!([[1, 3]]);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[2,1],"fields":[[0],[1]]}))
    );
    for (key, value) in [
        ("forward", json!(null)),
        ("forward", json!([[2, 3]])),
        ("forward", json!([[1, 0]])),
        ("forward", json!([[1, 10]])),
        ("forward", json!([[0, 1]])),
        ("forward", json!([[4, 1]])),
        ("forward", json!([[1, 2], [1, 3]])),
        ("forward", json!([[3, 2], [1, 3]])),
        ("forward", json!([[1, true]])),
        ("forward", json!([[1, 2, 3]])),
        ("columns", json!("CwAL")), // Two markers for the same target.
        ("columns", json!("AwAJ")), // Marker on an absent link.
        ("columns", json!("EwAJ")), // Marker on a dangling link.
        ("columns", json!("KwAJ")), // High padding bit.
        ("width", json!([0, 3, 2, 1])),
        ("width", json!([0, 1, 1, 1])),
    ] {
        let mut bad = packet.clone();
        bad[key] = value;
        assert!(run(&bad).is_none(), "{key}");
    }
}

#[test]
fn positional_rows_restore_one_based_ids_before_walking_links() {
    // Row one replaces two. Row two links to one, then to a dangling three.
    let mut packet = json!({"unicode":MemoryTerms::version(), "record_id":2,
        "binary":true,"bits":true,"positional":true, "width":[0,3,3,1], "columns":"IQI",
        "fields":[10,11], "schemas":[[11],[10]]});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0],[1]]}))
    );
    packet["columns"] = json!("IQY");
    assert_eq!(run(&packet), Some(json!({"indices":[1],"fields":[[1]]})));
    for (key, bad) in [
        ("positional", json!(false)),
        ("positional", json!(1)),
        ("bits", json!(false)),
        ("record_id", json!(0)),
        ("record_id", json!(3)),
        ("width", json!([1, 3, 3, 1])),
        ("width", json!([0, 1, 3, 1])),
        ("width", json!([0, 0, 0, 1])),
        ("columns", json!("IQ4")),
        ("columns", json!("oQY")),
        ("schemas", json!([[11]])),
    ] {
        let mut bad_packet = packet.clone();
        bad_packet[key] = bad;
        assert!(run(&bad_packet).is_none(), "{key}");
    }
}

#[test]
fn bit_rows_validate_high_padding_links_and_schema_positions() {
    let mut packet = json!({"unicode":MemoryTerms::version(), "record_id":1,
        "binary":true,"bits":true, "width":[17,17,17,1], "columns":"AAAQAAQAAQAACAAAAAQ",
        "fields":[10,11], "schemas":[[11],[10]]});
    let run = |p: &Value| MemoryHistory::evaluate(p);
    let expected = json!({"indices":[0,1],"fields":[[0],[1]]});
    assert_eq!(run(&packet), Some(expected.clone()));
    packet["width"] = json!([3, 3, 3, 1]);
    packet["columns"] = json!("AREAhA");
    assert_eq!(run(&packet), Some(expected));
    packet["columns"] = json!("AREAhg");
    assert_eq!(run(&packet), Some(json!({"indices":[1],"fields":[[1]]})));
    for (key, bad) in [
        ("bits", json!(false)),
        ("bits", json!(1)),
        ("binary", json!(false)),
        ("width", json!([62, 1, 1, 1])),
        ("width", json!([3, 3, 3, 0])),
        ("schemas", json!([[11]])),
        ("columns", json!("AREAjg")),
        ("columns", json!("AREEhA")),
        ("columns", json!("AREA")),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = bad;
        assert!(run(&invalid).is_none(), "{key}");
    }
    packet.as_object_mut().unwrap().remove("schemas");
    packet.as_object_mut().unwrap().remove("fields");
    packet["columns"] = json!("AAAIAAIAAAAABAAAAAI");
    packet["width"] = json!([17, 17, 17]);
    assert_eq!(run(&packet), Some(json!({"indices":[0,1]})));
}

#[test]
fn binary_rows_preserve_explicit_links_and_validate_every_cell() {
    // [2, 1, 0, 1], [1, 0, 2, 0], with two-byte id and predecessor.
    let mut packet = json!({"unicode":MemoryTerms::version(), "record_id":1,
        "binary":true, "width":[2,2,1,1], "columns":"AAIAAQABAAEAAAIA",
        "fields":[10,11], "schemas":[[11],[10]]});
    let run = |input: &Value| MemoryHistory::evaluate(input);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1],"fields":[[0],[1]]}))
    );
    // Explicit missing successor wins over the inferred link to 2.
    packet["columns"] = json!("AAIAAQABAAEAAAMA");
    assert_eq!(run(&packet), Some(json!({"indices":[1],"fields":[[1]]})));
    for (key, bad) in [
        ("binary", json!(false)),
        ("binary", json!(1)),
        ("width", json!([9, 1, 1, 1])),
        ("width", json!(1)),
        ("columns", json!("AAIAAQACAAEAAAIA")),
        ("columns", json!("AAIABwABAAEAAAIA")),
        ("columns", json!("AAIAAQABAAEAAAI")),
        ("columns", json!("AAIAAQABAAEAAAIA=")),
        ("columns", json!("AAIAAQABAAEAAAI!")),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = bad;
        assert!(run(&invalid).is_none(), "{key}");
    }
}

#[test]
fn dense_graph_reuses_duplicate_fork_rules_and_projects_by_schema() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "width":1,"columns":"2900310121011000",
        "fields":[10,11],"schemas":[[10],[11,10]]});
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[1,3],"fields":[[0,1],[0]]}))
    );
    for (key, bad) in [
        ("width", json!(0)),
        ("width", json!(17)),
        ("width", json!(true)),
        ("columns", json!("290031012101100")),
        ("columns", json!("290031012101100+")),
        ("columns", json!("2902310121011000")),
        ("columns", json!("2f00310121011000")),
        ("schemas", json!([[10], [11, 11]])),
        ("fields", json!([false])),
        ("deltas", json!(true)),
        ("unicode", json!("0.0.0")),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = bad;
        assert!(MemoryHistory::evaluate(&invalid).is_none(), "{key}");
    }
    packet.as_object_mut().unwrap().remove("schemas");
    assert!(MemoryHistory::evaluate(&packet).is_none());
    packet.as_object_mut().unwrap().remove("fields");
    packet["width"] = json!(2);
    packet["columns"] = json!("020900030100020100010002");
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[2,3]}))
    );
}

#[test]
fn zero_width_links_and_single_schema_still_walk_original_positions() {
    let packet = json!({"unicode":MemoryTerms::version(), "record_id":1,
        "width":[1,1,0,0], "columns":"322110", "fields":[10,11], "schemas":[[11,10]]});
    let run = |input: &Value| MemoryHistory::evaluate(input);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[0,1,2],"fields":[[0,1],[0,1],[0,1]]}))
    );
    let mut multiple = packet.clone();
    multiple["schemas"] = json!([[10], [11]]);
    assert!(run(&multiple).is_none());
    multiple["width"] = json!([2, 2, 0, 1]);
    multiple["columns"] = json!("030210201001001");
    assert_eq!(
        run(&multiple),
        Some(json!({"indices":[0,1,2],"fields":[[1],[0],[1]]}))
    );
    for bad in [
        json!([0, 1, 0, 0]),
        json!([1, 1, 0]),
        json!([1, 1, 0, false]),
        json!([1, 17, 0, 0]),
        json!([1, 1, 0, -1]),
        json!([1, 1, 0, 0, 0]),
    ] {
        let mut invalid = packet.clone();
        invalid["width"] = bad;
        assert!(run(&invalid).is_none());
    }
    let forward = json!({"unicode":MemoryTerms::version(), "record_id":1,
        "width":[1,0,1], "columns":"302312"});
    assert_eq!(run(&forward), Some(json!({"indices":[0]})));
}

#[test]
fn delta_columns_keep_absolute_schemas_duplicate_order_and_forward_link_precedence() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "sparse":true,"packed":true,"deltas":true,"key_codes":true,"key_refs":true,
        "fields":[10,11], "records":[[2,9,0,[10]],[1,-8,0,[11,10]],[-1,0,0,1],[-1,-1,0,0]]});
    // The decoded rows are [2,9,0], [3,1,0], [2,1,0], [1,0,0].
    // The last duplicate keeps its original slot, so id 3 wins the fork.
    let run = |p: &Value| MemoryHistory::evaluate(p);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[1,3],"fields":[[0,1],[0]]}))
    );
    packet["records"][3][2] = json!(2);
    assert_eq!(
        run(&packet),
        Some(json!({"indices":[2,3],"fields":[[0,1],[0]]}))
    );
    packet["records"][3][2] = json!(9);
    assert_eq!(run(&packet), Some(json!({"indices":[3],"fields":[[0]]})));
    for (path, bad) in [
        ("/deltas", json!(false)),
        ("/packed", json!(false)),
        ("/records/1/1", json!(-10)),
        ("/records/0/2", json!(13)),
        ("/records/2/0", json!(true)),
        ("/records/2/0", json!(u64::MAX)),
        ("/records/3/3", json!(2)),
    ] {
        let mut invalid = packet.clone();
        *invalid.pointer_mut(path).unwrap() = bad;
        assert!(run(&invalid).is_none(), "{path}");
    }
}

#[test]
fn coded_schemas_bind_original_field_order_and_reject_mixed_or_aliased_names() {
    let packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "sparse":true,"packed":true,"key_codes":true,"key_refs":true,
        "fields":[9,4,0,2], "records":[[3,0,0,[2,9,6]], [1,0,0,[0,4]], [2,1,0,0]]});
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[2,1],"fields":[[0,3],[1,2]]}))
    );
    for bad in [json!([9, 9]), json!(["9", 4]), json!([false]), json!([-1])] {
        let mut invalid = packet.clone();
        invalid["fields"] = bad.clone();
        assert!(MemoryHistory::evaluate(&invalid).is_none());
        let mut invalid = packet.clone();
        invalid["records"][0][3] = bad;
        assert!(MemoryHistory::evaluate(&invalid).is_none());
    }
    for key in ["packed", "fields", "key_codes", "key_refs"] {
        let mut invalid = packet.clone();
        invalid.as_object_mut().unwrap().remove(key);
        assert!(MemoryHistory::evaluate(&invalid).is_none());
    }
    let mut recursive = packet;
    recursive["records"][2][3] = json!(2);
    assert!(MemoryHistory::evaluate(&recursive).is_none());
}

#[test]
fn packed_symbols_reuse_chain_and_projection_rules() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"record_id":1,
        "sparse":true,"packed":true,"key_refs":true,"fields":["id","body"],
        "records":[[2,9,0,["id"]],[3,1,0,["body","id"]],[2,1,0,1],[1,0,0,0]]});
    // A duplicate replaces its value but retains its first slot. The
    // inferred winner is still 3, unless an explicit successor overrides it.
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[1,3],"fields":[[0,1],[0]]}))
    );
    packet["records"][3][2] = json!(2);
    packet["records"][2][2] = json!(1);
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[2,3],"fields":[[0,1],[0]]}))
    );
    packet["records"][3][2] = json!(9);
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[3],"fields":[[0]]}))
    );
    for bad in [
        json!([2, 1, 0]),
        json!([2, 1, 0, 1, 1]),
        json!([2, 1, 0, 2]),
        json!([2, true, 0, 1]),
        json!([2, 0, -1, 1]),
        json!([2, 0, 0, ["id", "id"]]),
        json!({"id":2}),
    ] {
        let mut invalid = packet.clone();
        invalid["records"][2] = bad;
        assert!(MemoryHistory::evaluate(&invalid).is_none());
    }
    for (key, value) in [
        ("packed", json!(false)),
        ("sparse", json!(false)),
        ("record_id", json!("1")),
    ] {
        let mut invalid = packet.clone();
        invalid[key] = value;
        assert!(MemoryHistory::evaluate(&invalid).is_none());
    }
}

#[test]
fn packed_long_chain_preserves_twenty_row_window_and_missing_member_decline() {
    let rows: Vec<_> = (1..=30_000).map(|i| json!([i, i - 1, 0])).collect();
    let mut packet = json!({"unicode":MemoryTerms::version(),"packed":true,"sparse":true,
        "record_id":1,"records":rows});
    let expected: Vec<_> = (29_980..30_000).rev().collect();
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":expected}))
    );
    packet["record_id"] = json!(30_001);
    assert!(MemoryHistory::evaluate(&packet).is_none());
}

#[test]
fn wide_unselected_schemas_are_checked_without_leaking_keys_into_history() {
    let wide: Vec<_> = (0..512).map(|i| format!("field{i}")).collect();
    let mut packet = json!({"unicode":MemoryTerms::version(), "record_id":"a",
    "fields":["field511", "id", "body"],
    "records":[
        {"id":"other","replaces":null,"replaced_by":null,"keys":wide},
        {"id":"a","replaces":null,"replaced_by":null,"keys":["body","id"]}
    ]});
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[1],"fields":[[1,2]]}))
    );
    packet["records"][0]["keys"][0] = json!("field511");
    assert!(MemoryHistory::evaluate(&packet).is_none());
}

#[test]
fn duplicate_slots_keep_first_position_and_explicit_missing_links_stop_search() {
    let mut rows = vec![
        row("a", None, None),
        row("b", Some("missing"), None),
        row("c", Some("a"), None),
        row("b", Some("a"), None),
    ];
    assert_eq!(MemoryHistory::chain(&rows, "a", false), Some(vec![2, 0]));
    rows[0]["replaced_by"] = json!("missing");
    assert_eq!(MemoryHistory::chain(&rows, "a", false), Some(vec![0]));
    rows[0]["replaced_by"] = json!("b");
    rows[3]["replaced_by"] = json!("a");
    assert_eq!(MemoryHistory::chain(&rows, "a", false), Some(vec![3, 0]));
    assert!(MemoryHistory::chain(&rows, "missing", false).is_none());
}

#[test]
fn sparse_schema_references_share_only_inline_names_and_keep_each_link() {
    let mut packet = json!({"unicode":MemoryTerms::version(),"sparse":true,"key_refs":true,
        "record_id":"a","fields":["status","id","replaces","body"],
        "records":[{"id":"outside","keys":["body","id","replaces"]},
                   {"id":"a","keys":["id","status"]},
                   {"id":"b","keys":0,"replaces":"a"},
                   {"id":"c","keys":0,"replaces":"b"},
                   {"id":"unselected","keys":1}]});
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[3,2,1],"fields":[[1,2,3],[1,2,3],[0,1]]}))
    );
    for (index, value) in [
        (2, json!(2)),
        (2, json!(4)),
        (4, json!(3)),
        (4, json!(-1)),
        (4, json!(true)),
        (0, json!(["id", "id"])),
        (4, json!(99)),
    ] {
        let mut bad = packet.clone();
        bad["records"][index]["keys"] = value;
        assert!(MemoryHistory::evaluate(&bad).is_none());
    }
    packet["key_refs"] = json!(false);
    assert!(MemoryHistory::evaluate(&packet).is_none());
    packet.as_object_mut().unwrap().remove("key_refs");
    assert!(MemoryHistory::evaluate(&packet).is_none());
}

#[test]
fn projected_history_keeps_field_order_and_last_duplicate_row_presence() {
    let packet = json!({"unicode":MemoryTerms::version(),"record_id":"a",
    "fields":["id","status","body","created_at","not_when"],
    "records":[
        {"id":"b","replaces":"other","replaced_by":null,"keys":["id","not_when"]},
        {"id":"a","replaces":null,"replaced_by":null,"keys":["status","id"]},
        {"id":"b","replaces":"a","replaced_by":null,"keys":["created_at","body","id","unused"]}
    ]});
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[2,1],"fields":[[0,2,3],[0,1]]}))
    );
}

#[test]
fn projected_history_caps_field_plans_with_the_existing_chain_limit() {
    let records: Vec<Value> = (0..30)
        .map(|i| {
            json!({"id":i.to_string(),
        "replaces":(i>0).then(|| (i-1).to_string()),"replaced_by":null,
        "keys":if i%2==0 {vec!["id","body"]} else {vec!["id"]}})
        })
        .collect();
    let mut packet = request("0", records);
    packet["fields"] = json!(["body", "id"]);
    let indices: Vec<usize> = (10..30).rev().collect();
    let fields: Vec<Vec<usize>> = indices
        .iter()
        .map(|i| if i % 2 == 0 { vec![0, 1] } else { vec![1] })
        .collect();
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":indices,"fields":fields}))
    );
}

#[test]
fn projected_history_declines_open_or_ambiguous_field_schemas() {
    let good = json!({"unicode":MemoryTerms::version(),"record_id":"a","fields":["id"],
        "records":[{"id":"a","replaces":null,"replaced_by":null,"keys":["id"]}]});
    for value in [
        json!(null),
        json!(true),
        json!(["id", "id"]),
        json!(["id", 1]),
    ] {
        let mut packet = good.clone();
        packet["fields"] = value;
        assert!(MemoryHistory::evaluate(&packet).is_none());
    }
    for value in [
        json!(null),
        json!(true),
        json!(["id", "id"]),
        json!(["id", 1]),
    ] {
        let mut packet = good.clone();
        packet["records"][0]["keys"] = value;
        assert!(MemoryHistory::evaluate(&packet).is_none());
    }
    let mut legacy = request("a", vec![row("a", None, None)]);
    legacy["fields"] = json!(["id"]);
    assert!(MemoryHistory::evaluate(&legacy).is_none());
    let mut packet = good.clone();
    packet["records"][0]["extra"] = json!(true);
    assert!(MemoryHistory::evaluate(&packet).is_none());
    let mut packet = good;
    packet["extra"] = json!(true);
    assert!(MemoryHistory::evaluate(&packet).is_none());
}

fn row(id: &str, replaces: Option<&str>, replaced_by: Option<&str>) -> Value {
    json!({
        "id": id,
        "replaces": replaces,
        "replaced_by": replaced_by,
    })
}

fn request(record_id: &str, records: Vec<Value>) -> Value {
    json!({
        "unicode": MemoryTerms::version(),
        "record_id": record_id,
        "records": records,
    })
}

#[test]
fn linear_chain_from_any_member_returns_newest_first_indices() {
    let records = vec![
        row("node:mid", Some("node:old"), Some("node:new")),
        row("standalone", Some(""), None),
        row("node:old", None, Some("node:mid")),
        row("node:new", Some("node:mid"), Some("")),
    ];
    for id in ["node:old", "node:mid", "node:new"] {
        assert_eq!(
            MemoryHistory::evaluate(&request(id, records.clone())),
            Some(json!({ "indices": [3, 0, 2] }))
        );
    }
    assert_eq!(
        MemoryHistory::evaluate(&request("standalone", records)),
        Some(json!({ "indices": [1] }))
    );
}

#[test]
fn inferred_forward_links_recover_interrupted_predecessor_retire() {
    let records = vec![
        row("first", None, None),
        row("second", Some("first"), Some("")),
        row("third", Some("second"), None),
    ];
    for id in ["first", "second", "third"] {
        assert_eq!(
            MemoryHistory::evaluate(&request(id, records.clone())),
            Some(json!({ "indices": [2, 1, 0] }))
        );
    }
}

#[test]
fn explicit_nonempty_dangling_replaced_by_wins_over_inferred_following() {
    let dangling = vec![
        row("origin", None, Some("missing-next")),
        row("inferred", Some("origin"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("origin", dangling)),
        Some(json!({ "indices": [0] }))
    );
    let empty_explicit = vec![
        row("origin", None, Some("")),
        row("inferred", Some("origin"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("origin", empty_explicit)),
        Some(json!({ "indices": [1, 0] }))
    );
}

#[test]
fn branches_follow_explicit_winner_or_last_ordered_inferred_follower() {
    let inferred = vec![
        row("root", None, None),
        row("branch_a", Some("root"), None),
        row("leaf_a", Some("branch_a"), None),
        row("branch_b", Some("root"), None),
        row("leaf_b", Some("branch_b"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("root", inferred.clone())),
        Some(json!({ "indices": [4, 3, 0] }))
    );
    assert_eq!(
        MemoryHistory::evaluate(&request("branch_a", inferred)),
        Some(json!({ "indices": [2, 1, 0] }))
    );

    let explicit = vec![
        row("root", None, Some("branch_a")),
        row("branch_a", Some("root"), None),
        row("leaf_a", Some("branch_a"), None),
        row("branch_b", Some("root"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("root", explicit)),
        Some(json!({ "indices": [2, 1, 0] }))
    );
}

#[test]
fn duplicate_ids_use_last_row_index_and_first_insertion_order_for_forks() {
    // fork_a appears after fork_b in raw input due to index 2, but keeps its
    // first insertion slot (before fork_b) in by_id.values(), so fork_b wins.
    let records = vec![
        row("fork_a", Some("other"), None),
        row("fork_b", Some("root"), None),
        row("fork_a", Some("root"), None),
        row("root", None, None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("root", records.clone())),
        Some(json!({ "indices": [1, 3] }))
    );
    assert_eq!(
        MemoryHistory::evaluate(&request("fork_a", records)),
        Some(json!({ "indices": [2, 3] }))
    );

    // Reversing first insertion slots flips the inferred fork winner to fork_a
    // even though fork_b is updated last in raw input at index 2.
    let reversed = vec![
        row("fork_b", Some("root"), None),
        row("fork_a", Some("root"), None),
        row("fork_b", Some("root"), None),
        row("root", None, None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("root", reversed.clone())),
        Some(json!({ "indices": [1, 3] }))
    );
    assert_eq!(
        MemoryHistory::evaluate(&request("fork_b", reversed)),
        Some(json!({ "indices": [2, 3] }))
    );
}

#[test]
fn cycles_terminate_in_both_forward_and_backward_walks() {
    let self_loop = vec![row("solo", Some("solo"), Some("solo"))];
    assert_eq!(
        MemoryHistory::evaluate(&request("solo", self_loop)),
        Some(json!({ "indices": [0] }))
    );

    let mutual = vec![
        row("a", Some("b"), Some("b")),
        row("b", Some("a"), Some("a")),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("a", mutual)),
        Some(json!({ "indices": [1, 0] }))
    );

    let inferred_cycle = vec![
        row("a", Some("c"), None),
        row("b", Some("a"), None),
        row("c", Some("b"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("a", inferred_cycle)),
        Some(json!({ "indices": [2, 1, 0] }))
    );

    let backward_lasso = vec![
        row("n1", Some("n2"), Some("n2")),
        row("n2", Some("n1"), Some("n3")),
        row("n3", Some("n2"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("n3", backward_lasso)),
        Some(json!({ "indices": [2, 1, 0] }))
    );
}

#[test]
fn missing_predecessor_stops_backward_walk_cleanly() {
    let records = vec![
        row("mid", Some("missing-oldest"), None),
        row("latest", Some("mid"), None),
    ];
    assert_eq!(
        MemoryHistory::evaluate(&request("mid", records)),
        Some(json!({ "indices": [1, 0] }))
    );
}

#[test]
fn checked_store_attests_only_an_older_member_on_a_reciprocal_chain() {
    let records = (0..30)
        .map(|i| {
            json!({"id":format!("{i:016x}"),
            "replaces":(i>0).then(||format!("{:016x}",i-1))})
        })
        .collect();
    let mut input = request("0000000000000000", records);
    input["fields"] = json!(["id", "replaces"]);
    let original = MemoryHistory::store_items(input.clone()).unwrap();
    assert_eq!(original["items"].as_array().unwrap().len(), 20);
    assert!(original.get("member").is_none());
    input["require_record"] = json!(true);
    for start in [0, 9, 10] {
        input["record_id"] = json!(format!("{start:016x}"));
        let packet = MemoryHistory::store_items(input.clone()).unwrap();
        assert_eq!(packet["items"], original["items"]);
        if start == 10 {
            assert!(packet.get("member").is_none());
        } else {
            assert_eq!(
                packet["member"],
                json!({"id":input["record_id"], "offset":29-start})
            );
        }
    }
    input["record_id"] = json!("0000000000000000");
    input["records"][0]["replaced_by"] = json!("0000000000000002");
    let disconnected = MemoryHistory::store_items(input.clone()).unwrap();
    assert!(disconnected.get("member").is_none());
    input["records"][0]["replaced_by"] = json!("0000000000000001");
    input["records"][29]["replaced_by"] = input["record_id"].clone();
    let cycle = MemoryHistory::store_items(input.clone()).unwrap();
    assert!(cycle.get("member").is_none());
    input["require_record"] = json!(false);
    assert!(MemoryHistory::store_items(input).is_none());
}

#[test]
fn backward_walk_caps_at_twenty_indices_after_longer_forward_walk() {
    let mut records = Vec::new();
    for i in 0..25 {
        let id = format!("r{i}");
        let prev = (i > 0).then(|| format!("r{}", i - 1));
        records.push(json!({
            "id": id,
            "replaces": prev,
            "replaced_by": Value::Null,
        }));
    }
    let expected: Vec<usize> = (5..25).rev().collect();
    assert_eq!(
        MemoryHistory::evaluate(&request("r0", records)),
        Some(json!({ "indices": expected }))
    );
}

#[test]
fn malformed_schema_unicode_types_and_missing_target_decline() {
    let valid_row = row("a", None, None);
    assert!(MemoryHistory::evaluate(&json!(null)).is_none());
    assert!(MemoryHistory::evaluate(&json!([])).is_none());
    assert!(MemoryHistory::evaluate(&request("a", vec![])).is_none());
    assert!(MemoryHistory::evaluate(&request("missing", vec![valid_row.clone()])).is_none());

    let mut bad_unicode = request("a", vec![valid_row.clone()]);
    bad_unicode["unicode"] = json!("0.0.0");
    assert!(MemoryHistory::evaluate(&bad_unicode).is_none());

    let mut extra_top = request("a", vec![valid_row.clone()]);
    extra_top["extra"] = json!(true);
    assert!(MemoryHistory::evaluate(&extra_top).is_none());

    assert!(MemoryHistory::evaluate(&json!({
        "unicode": MemoryTerms::version(),
        "record_id": "a",
        "other": [valid_row.clone()],
    }))
    .is_none());

    assert!(MemoryHistory::evaluate(&json!({
        "unicode": MemoryTerms::version(),
        "record_id": 123,
        "records": [valid_row.clone()],
    }))
    .is_none());

    for bad_row in [
        json!(null),
        json!({"id": "b", "replaces": null}),
        json!({"id": "b", "replaces": null, "replaced_by": null, "body": "extra"}),
        json!({"id": "b", "replaces": null, "unknown": null}),
        json!({"id": null, "replaces": null, "replaced_by": null}),
        json!({"id": "b", "replaces": 1, "replaced_by": null}),
        json!({"id": "b", "replaces": null, "replaced_by": false}),
        json!({"id": "b", "replaces": [], "replaced_by": null}),
    ] {
        assert!(MemoryHistory::evaluate(&request("a", vec![valid_row.clone(), bad_row])).is_none());
    }
}

#[test]
fn sparse_links_preserve_reverse_lookup_and_reject_unknown_fields() {
    let mut packet = request(
        "a",
        vec![json!({"id":"a"}), json!({"id":"b","replaces":"a"})],
    );
    assert!(MemoryHistory::evaluate(&packet).is_none());
    packet["sparse"] = json!(true);
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[1,0]}))
    );
    packet["records"][0]["replaced_by"] = json!(false);
    assert_eq!(
        MemoryHistory::evaluate(&packet),
        Some(json!({"indices":[1,0]}))
    );
    packet["records"][0]["replaced_by"] = json!(true);
    assert!(MemoryHistory::evaluate(&packet).is_none());
    packet["records"][0]["replaced_by"] = json!(null);
    packet["records"][0]["other"] = json!(null);
    assert!(MemoryHistory::evaluate(&packet).is_none());
}
