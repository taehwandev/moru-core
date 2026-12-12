//! owner: double capture and checkpoint fixtures; allowed imports: consistency probe and serde_json;
//! forbidden imports: filesystem, processes, lifecycle, storage and network;
//! callers/tests: LoopRun, test_agent_loop_inputs and test_agent_loop_state;
//! verification: ordered errors, exact restoration, observed results and legacy replies.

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

fn observation() -> Value {
    let mut input = scans(false);
    input["after"] = input["current"].clone();
    input["stable"] = json!(true);
    input
}

#[test]
fn successful_baseline_is_distinct_from_checkpoint_only_success() {
    assert_eq!(compare(&scans(false)), Some(json!({"status":"ok"})));
    assert_eq!(compare(&observation()), Some(json!({"status":"observed"})));
}

#[test]
fn an_owned_edit_can_be_recorded_without_matching_checkpoint_bytes() {
    let mut input = observation();
    input["checkpoint"]["owned"]["file"] = json!({"missing":true});
    assert_eq!(compare(&input), Some(json!({"status":"observed"})));
}

#[test]
fn changed_during_verification_rejects_even_if_current_matches_after() {
    let mut input = observation();
    input["stable"] = json!(false);
    assert_eq!(compare(&input), Some(json!({"status":"changed"})));
}

#[test]
fn after_must_match_the_owned_bytes_and_mode() {
    for field in ["sha256", "mode"] {
        let mut input = observation();
        let changed = if field == "mode" {
            json!(493)
        } else {
            json!("new")
        };
        input["after"]["owned"]["file"][field] = changed;
        assert_eq!(compare(&input), Some(json!({"status":"changed"})));
    }
}

#[test]
fn after_must_match_the_complete_captured_scope() {
    for field in ["head", "index", "outside", "owned", "verifiers"] {
        let mut input = observation();
        input["after"][field] = match field {
            "owned" | "verifiers" => json!({}),
            _ => json!("other"),
        };
        assert_eq!(compare(&input), Some(json!({"status":"changed"})));
    }
}

#[test]
fn racing_scans_precede_both_scope_and_observation_failures() {
    let mut input = observation();
    input["accepted"]["outside"] = json!("later");
    input["checkpoint"]["index"] = json!("earlier");
    input["stable"] = json!(false);
    assert_eq!(compare(&input), Some(json!({"status":"unstable"})));
}

#[test]
fn checkpoint_diagnostics_precede_result_failures() {
    let mut input = observation();
    input["stable"] = json!(false);
    input["checkpoint"]["verifiers"]["case"]["mode"] = json!(493);
    assert_eq!(compare(&input), Some(json!({"status":"verifiers"})));
    input["checkpoint"]["head"] = json!("earlier");
    assert_eq!(compare(&input), Some(json!({"status":"head"})));
    input["checkpoint"]["owned"] = json!({});
    assert_eq!(compare(&input), Some(json!({"status":"invalid"})));
}

#[test]
fn incomplete_observation_never_gets_checkpoint_only_success() {
    for key in ["after", "stable"] {
        let mut input = observation();
        input.as_object_mut().unwrap().remove(key);
        assert!(compare(&input).is_none());
        input["other"] = json!(true);
        assert!(compare(&input).is_none());
    }
}

#[test]
fn malformed_observed_identity_or_boolean_declines() {
    let mut input = observation();
    input["stable"] = json!(1);
    assert!(compare(&input).is_none());
    input["stable"] = json!(true);
    input["after"]["owned"]["file"]["mode"] = json!("420");
    assert!(compare(&input).is_none());
}

#[test]
fn restoration_and_recording_are_separate_requests() {
    let mut input = observation();
    input["restored"] = json!(true);
    assert!(compare(&input).is_none());
}
