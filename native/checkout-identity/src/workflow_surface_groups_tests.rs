//! owner: ordered document expansion for admitted surface rules.
//! allowed imports: workflow query dispatch and JSON.
//! forbidden imports: filesystem, Git, providers and routing decisions.
//! callers/tests: workflow_doc_surfaces and workflow_doc_graph_build.
//! verification: order, direct entries, missing sets, malformed input and caps.
use super::super::WorkflowQueryProcess;
use serde_json::{json, Value};

fn expand(sets: Value, groups: Value) -> Option<Value> {
    WorkflowQueryProcess::dispatch("surface-rules-schema", || {
        Some(json!({"payload":{"schema_version":1,"doc_sets":sets},"groups":groups}))
    })?
    .get("groups")
    .cloned()
}

#[test]
fn rule_order_overrides_object_key_order() {
    let sets = json!({"a":["same","a"], "z":["z","same"]});
    let rows = json!([[["z", "a"], null], [["a", "z"], null]]);
    assert_eq!(
        expand(sets, rows),
        Some(json!([[[0, 0], [0, 1], [1, 1]], [[0, 0], [0, 1], [1, 0]]]))
    );
}

#[test]
fn repeated_sets_and_direct_docs_keep_the_first_source() {
    let rows = json!([[["x", "x"], ["a", "b", "b"]], [[], ["a", "a"]]]);
    assert_eq!(
        expand(json!({"x":["a","a"]}), rows),
        Some(json!([[[0, 0], [2, 1]], [[0, 0]]]))
    );
}

#[test]
fn missing_sets_do_not_shift_neighboring_coordinates() {
    let rows = json!([[["gone", "x"], ["b"]], [["gone"], null]]);
    assert_eq!(
        expand(json!({"x":["a"]}), rows),
        Some(json!([[[1, 0], [2, 0]], []]))
    );
}

#[test]
fn malformed_documents_preserve_the_original_offsets() {
    let sets = json!({"x":false,"y":[null,3,"doc",{}]});
    let rows = json!([[["x", "y"], {}], [[], [false, "doc"]]]);
    assert_eq!(expand(sets, rows), Some(json!([[[1, 2]], [[0, 1]]])));
}

#[test]
fn blank_documents_are_filtered_without_trimming_real_paths() {
    let rows = json!([[[], ["\x1f", "\u{a0}", " 문서 ", "문서"]], [[], null]]);
    assert_eq!(expand(json!({}), rows), Some(json!([[[0, 2], [0, 3]], []])));
}

#[test]
fn malformed_group_or_name_declines_the_entire_projection() {
    for bad in [
        json!({}),
        json!([[false], null]),
        json!([[]]),
        json!([[], null, 1]),
    ] {
        assert_eq!(expand(json!({}), json!([[[], ["ok"]], bad])), None);
    }
}

#[test]
fn group_and_inventory_response_modes_are_exclusive() {
    let input = json!({"payload":{"schema_version":1,"doc_sets":{}},"groups":[[[],null],[[],null]],"inventory":[]});
    assert_eq!(
        WorkflowQueryProcess::dispatch("surface-rules-schema", || Some(input)),
        None
    );
}

#[test]
fn absent_single_and_excess_groups_are_declined() {
    for count in [0, 1, 1025] {
        assert_eq!(
            expand(json!({}), json!(vec![json!([[], null]); count])),
            None
        );
    }
}

#[test]
fn repeated_references_are_bounded_before_deduplication() {
    let sets = json!({"x":vec!["a";256]});
    let rows = json!([[vec!["x"; 64], null], [[], null]]);
    assert_eq!(expand(sets, rows), None);
}

#[test]
fn an_unreferenced_set_never_uses_the_expansion_budget() {
    let sets = json!({"unrelated":vec!["a";16385]});
    let rows = json!([[[], ["b"]], [[], ["b"]]]);
    assert_eq!(expand(sets, rows), Some(json!([[[0, 0]], [[0, 0]]])));
}
