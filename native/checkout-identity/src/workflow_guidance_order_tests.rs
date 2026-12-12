//! owner: first occurrences in repeated guidance contract selections.
//! allowed imports: parent guidance batch, workflow query dispatch and JSON.
//! forbidden imports: providers, filesystem, Git and route policy.
//! callers/tests: workflow_doc_resolution.py and the private order projection.
//! verification: pointer and core exclusions, original offsets, malformed input and caps.
use super::super::WorkflowQueryProcess;
use super::{first_slots, MAX_ROWS};
use serde_json::json;

#[test]
fn pointers_keep_only_the_first_reference() {
    assert_eq!(
        first_slots(&json!([0, 0, 1, 0]), &["reference", "both"]),
        Some(vec![1, 4, 5])
    );
}

#[test]
fn core_contracts_never_insert_a_reference() {
    assert_eq!(
        first_slots(&json!([0, 1, 0, 1]), &["entrypoint", "entrypoint"]),
        Some(vec![0, 2])
    );
}

#[test]
fn substantive_skills_keep_entrypoint_then_reference() {
    assert_eq!(
        first_slots(&json!([0, 1, 1, 0]), &["both", "both"]),
        Some(vec![0, 1, 2, 3])
    );
}

#[test]
fn gaps_from_prior_repetitions_preserve_original_offsets() {
    let actions = ["entrypoint", "reference", "both", "entrypoint"];
    assert_eq!(
        first_slots(&json!([0, 1, 0, 2, 2, 3, 1]), &actions),
        Some(vec![0, 3, 6, 7, 10])
    );
}

#[test]
fn out_of_order_first_appearances_decline() {
    for order in [json!([1, 0, 1]), json!([0, 2, 1]), json!([0, 1, 2])] {
        assert_eq!(first_slots(&order, &["both", "entrypoint"]), None);
    }
}

#[test]
fn every_admitted_skill_must_appear() {
    assert_eq!(first_slots(&json!([0, 0, 0]), &["both", "both"]), None);
    assert_eq!(first_slots(&json!([0, 1, 0]), &["both", "unknown"]), None);
}

#[test]
fn only_unsigned_integer_ordinals_are_admitted() {
    for bad in [json!(true), json!(null), json!(-1), json!("0"), json!(0.5)] {
        assert_eq!(first_slots(&json!([0, 1, bad]), &["both", "both"]), None);
    }
}

#[test]
fn ordinary_and_single_skill_inputs_have_no_projection() {
    assert_eq!(first_slots(&json!([0, 1]), &["both", "both"]), None);
    assert_eq!(first_slots(&json!([0, 0]), &["both"]), None);
    assert_eq!(first_slots(&json!({}), &["both", "both"]), None);
}

#[test]
fn maximum_order_counts_raw_slots_even_for_duplicates() {
    let actions = ["both", "reference"];
    let mut rows = vec![0; MAX_ROWS / 2];
    rows[1] = 1;
    assert_eq!(first_slots(&json!(rows), &actions), Some(vec![0, 1, 3]));
    rows.push(1);
    assert_eq!(first_slots(&json!(rows), &actions), None);
}

#[test]
fn ordinal_extension_cannot_bypass_contract_path_admission() {
    let payload = json!({"root":"/", "paths":["../a/SKILL.md", "b/SKILL.md"], "order":[0,1,0]});
    assert_eq!(
        WorkflowQueryProcess::dispatch("doc-guidance-batch", || Some(payload)),
        None
    );
}
