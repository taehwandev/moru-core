//! owner: validation-only document positions in the surface schema reply.
//! allowed imports: workflow query dispatch and JSON.
//! forbidden imports: filesystem, routing decisions, Git and providers.
//! callers/tests: workflow_validate.py and surface map fixtures.
//! verification: ordinary loads, order, unknown names, sparse entries and bounds.
use super::super::WorkflowQueryProcess;
use serde_json::{json, Value};

fn check(payload: Value, order: Value) -> Value {
    WorkflowQueryProcess::dispatch("surface-rules-schema", || {
        Some(json!({"payload":payload,"inventory":order}))
    })
    .unwrap()
}

#[test]
fn ordinary_schema_reads_do_not_expand_inventory() {
    let payload = json!({"schema_version":1,"doc_sets":{"x":["a.md"]}});
    let result =
        WorkflowQueryProcess::dispatch("surface-rules-schema", || Some(json!({"payload":payload})));
    assert_eq!(result, Some(json!({"state":"valid"})));
}

#[test]
fn unsupported_schemas_never_project_paths() {
    assert_eq!(check(json!([]), json!([])), json!({"state":"not_object"}));
    for version in [json!(false), json!(2), json!("1")] {
        assert_eq!(
            check(json!({"schema_version":version}), json!([])),
            json!({"state":"unsupported"})
        );
    }
}

#[test]
fn numeric_and_boolean_version_one_keep_python_equality() {
    for version in [json!(1.0), json!(true)] {
        let result = check(json!({"schema_version":version}), json!([]));
        assert_eq!(result["inventory"], json!({"docs":[],"unknown":[]}));
    }
}

#[test]
fn first_occurrence_wins_across_all_four_sources() {
    let rules = json!({
        "schema_version":1,"doc_sets":{"z":["a","a"],"a":["a","b"]},
        "request_intents":[{"docs":["a","c"]}],"path_surfaces":[{"docs":["d"]}],
        "project_signals":[{"docs":["c","e"]}]
    });
    let result = check(rules, json!(["z", "a"]));
    assert_eq!(
        result["inventory"]["docs"],
        json!([[0, 0, 0], [0, 1, 1], [1, 0, 1], [2, 0, 0], [3, 0, 1]])
    );
}

#[test]
fn unknown_set_positions_keep_duplicate_diagnostics() {
    let rules = json!({"schema_version":1,"doc_sets":{"known":[]},
        "request_intents":[{"doc_sets":["missing","known","missing"]}],
        "path_surfaces":[{"doc_sets":["missing"]}],"project_signals":[{"doc_sets":["new"]}]});
    let result = check(rules, json!(["known"]));
    assert_eq!(
        result["inventory"]["unknown"],
        json!([[1, 0, 0], [1, 0, 2], [2, 0, 0], [3, 0, 0]])
    );
}

#[test]
fn malformed_entries_keep_original_indices() {
    let rules = json!({"schema_version":1,"doc_sets":{"defined":false},
        "request_intents":[false,{"docs":[0,"x"],"doc_sets":["defined",null,"unknown"]}],
        "path_surfaces":{"docs":["ignored"]}});
    let result = check(rules, json!(["defined"]));
    assert_eq!(
        result["inventory"],
        json!({"docs":[[1,1,1]],"unknown":[[1,1,2]]})
    );
}

#[test]
fn blank_entries_use_python_whitespace_but_paths_keep_spaces() {
    let rules =
        json!({"schema_version":1,"doc_sets":{"x":["\u{2003}","\x1f"," 문서 ","문서","문서"]}});
    let result = check(rules, json!(["x"]));
    assert_eq!(result["inventory"]["docs"], json!([[0, 0, 2], [0, 0, 3]]));
}

#[test]
fn stale_order_cannot_change_position_meaning() {
    let rules = json!({"schema_version":1,"doc_sets":{"b":["b"],"a":["a"]}});
    for order in [json!(["a", "b"]), json!([]), json!(true)] {
        assert_eq!(check(rules.clone(), order), json!({"state":"valid"}));
    }
}

#[test]
fn excess_unknowns_suppress_inventory_instead_of_truncating() {
    let rules = json!({"schema_version":1,"request_intents":[{"doc_sets":vec!["gone";2049]}]});
    assert_eq!(check(rules, json!([])), json!({"state":"valid"}));
}

#[test]
fn document_limit_counts_distinct_names() {
    let mut names: Vec<_> = (0..4096).map(|i| i.to_string()).collect();
    names.push("1".into());
    let first = check(
        json!({"schema_version":1,"doc_sets":{"x":names}}),
        json!(["x"]),
    );
    assert_eq!(first["inventory"]["docs"].as_array().unwrap().len(), 4096);
    names.push("new".into());
    let next = check(
        json!({"schema_version":1,"doc_sets":{"x":names}}),
        json!(["x"]),
    );
    assert_eq!(next, json!({"state":"valid"}));
}
