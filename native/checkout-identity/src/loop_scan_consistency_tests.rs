//! owner: double capture and checkpoint fixtures; allowed imports: consistency probe and serde_json;
//! forbidden imports: filesystem, processes, lifecycle, storage and network;
//! callers/tests: LoopRun.begin, LoopRun.reserve and test_agent_loop_inputs;
//! verification: ordered errors, exact restoration, owned changes and legacy replies.

use super::compare;
use serde_json::{json, Value};

fn scans(restored: bool) -> Value {
    let snapshot = json!({"head":"head","index":"index","outside":"stable",
        "owned":{"file":{"sha256":"old","mode":420}},
        "verifiers":{"case":{"sha256":"test","mode":420}}});
    json!({"current":snapshot, "accepted":snapshot, "checkpoint":snapshot, "restored":restored})
}

#[test]
fn original_capture_keeps_the_boolean_envelope() {
    let mut input = scans(true);
    input.as_object_mut().unwrap().remove("restored");
    input.as_object_mut().unwrap().remove("checkpoint");
    assert_eq!(compare(&input), Some(json!({"stable":true})));
    input["accepted"]["head"] = json!("later");
    assert_eq!(compare(&input), Some(json!({"stable":false})));
}

#[test]
fn begin_requires_exact_restoration_even_for_executable_mode() {
    let mut input = scans(true);
    assert_eq!(compare(&input), Some(json!({"status":"ok"})));
    input["checkpoint"]["owned"]["file"]["mode"] = json!(493);
    assert_eq!(compare(&input), Some(json!({"status":"owned"})));
}

#[test]
fn reserve_permits_a_new_owned_file_only_in_the_declared_set() {
    let mut input = scans(false);
    input["checkpoint"]["owned"]["file"] = json!({"missing":true});
    assert_eq!(compare(&input), Some(json!({"status":"ok"})));
    input["checkpoint"]["owned"] = json!({});
    assert_eq!(compare(&input), Some(json!({"status":"invalid"})));
}

#[test]
fn reserve_still_refuses_owned_changes_between_scans() {
    let mut input = scans(false);
    input["accepted"]["owned"]["file"]["sha256"] = json!("new");
    assert_eq!(compare(&input), Some(json!({"status":"unstable"})));
}

#[test]
fn competing_scan_mismatch_wins_over_checkpoint_errors() {
    let mut input = scans(true);
    input["accepted"]["outside"] = json!("later");
    input["checkpoint"] = Value::Null;
    assert_eq!(compare(&input), Some(json!({"status":"unstable"})));
}

#[test]
fn invalid_owned_set_wins_over_head_drift() {
    let mut input = scans(true);
    input["checkpoint"]["head"] = json!("old");
    input["checkpoint"]["owned"] = json!({});
    assert_eq!(compare(&input), Some(json!({"status":"invalid"})));
}

#[test]
fn external_drift_precedes_owned_restoration_errors() {
    let mut input = scans(true);
    input["checkpoint"]["owned"]["file"] = json!({"missing":true});
    for field in ["outside", "index", "head"] {
        input["checkpoint"][field] = json!("changed");
        assert_eq!(compare(&input), Some(json!({"status":field})));
    }
}

#[test]
fn reserve_refuses_verifier_drift() {
    let mut input = scans(false);
    input["checkpoint"]["verifiers"]["case"]["sha256"] = json!("other");
    assert_eq!(compare(&input), Some(json!({"status":"verifiers"})));
}

#[test]
fn malformed_checkpoint_or_second_scan_declines() {
    for snapshot in ["accepted", "checkpoint"] {
        let mut input = scans(true);
        input[snapshot]["verifiers"]["case"] = json!({"mode":"unexpected"});
        assert!(compare(&input).is_none());
    }
}

#[test]
fn partial_or_nonboolean_mode_cannot_downgrade_to_plain_capture() {
    let mut input = scans(false);
    input["restored"] = json!(0);
    assert!(compare(&input).is_none());
    input.as_object_mut().unwrap().remove("restored");
    assert!(compare(&input).is_none());
}
