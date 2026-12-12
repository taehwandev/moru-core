//! owner: candidate verification and frozen verdict fixtures; allowed imports: acceptance, serde_json;
//! forbidden imports: filesystem, state writes, processes and providers;
//! callers/tests: test_agent_loop_state and test_native_loop_status;
//! verification: refusal order, exact thresholds and legacy status replies.

use super::verify;
use serde_json::{json, Value};

fn request() -> Value {
    let old = json!({"head":"commit","index":"index","outside":"stable","verifiers":{},
        "owned":{"file":{"mode":420,"sha256":"old"}}});
    let mut candidate = old.clone();
    candidate["owned"]["file"]["sha256"] = json!("new");
    json!({
        "current":candidate, "candidate":candidate, "accepted":old, "passed":true,
        "criterion":{"timely":true,"regression":true,"goal":false,
            "value":9.5,"baseline":10,"metric":{"direction":"min","min_delta":0.5}}
    })
}

#[test]
fn improvement_can_be_accepted_before_reaching_goal() {
    assert_eq!(
        verify(&request()),
        Some(json!({"status":"ok","verdict":{"improves":true,"goal":false}}))
    );
}

#[test]
fn maximum_threshold_is_inclusive_and_distinct_from_goal() {
    let mut input = request();
    input["criterion"]["metric"]["direction"] = json!("max");
    input["criterion"]["goal"] = json!(true);
    for (value, improves) in [(10.5, true), (10.499999999999998, false)] {
        input["criterion"]["value"] = json!(value);
        assert_eq!(
            verify(&input).unwrap()["verdict"],
            json!({"improves":improves,"goal":true})
        );
    }
}

#[test]
fn without_metric_green_regressions_alone_cannot_win() {
    let mut input = request();
    for field in ["value", "baseline", "metric"] {
        input["criterion"][field] = Value::Null;
    }
    for reached in [false, true] {
        input["criterion"]["goal"] = json!(reached);
        assert_eq!(
            verify(&input).unwrap()["verdict"],
            json!({"improves":reached,"goal":reached})
        );
    }
}

#[test]
fn changed_owned_identity_cannot_reuse_observed_verdict() {
    let mut input = request();
    input["current"]["owned"]["file"]["mode"] = json!(493);
    assert_eq!(verify(&input), Some(json!({"status":"changed"})));
}

#[test]
fn drift_precedes_regression_and_criterion_failures() {
    let mut input = request();
    input["passed"] = json!(false);
    input["criterion"] = Value::Null;
    input["current"]["outside"] = json!("drift");
    input["current"]["head"] = json!("other");
    assert_eq!(verify(&input), Some(json!({"status":"head"})));
    input["current"]["owned"] = json!({});
    assert_eq!(verify(&input), Some(json!({"status":"invalid"})));
}

#[test]
fn failed_regression_excludes_even_an_improved_measurement() {
    let mut input = request();
    input["passed"] = json!(false);
    input["criterion"]["regression"] = json!(false);
    input["criterion"]["goal"] = json!(true);
    assert_eq!(verify(&input), Some(json!({"status":"changed"})));
}

#[test]
fn large_integer_difference_is_left_to_python() {
    let mut input = request();
    input["criterion"]["baseline"] = json!((1_u64 << 55) + 1);
    input["criterion"]["value"] = json!(1_u64 << 55);
    assert!(verify(&input).is_none());
}

#[test]
fn untimely_or_inconsistent_observations_decline() {
    for field in ["timely", "regression"] {
        let mut input = request();
        input["criterion"][field] = json!(false);
        assert!(verify(&input).is_none());
    }
}

#[test]
fn malformed_measurement_cannot_silently_become_a_status_reply() {
    let mut input = request();
    input["criterion"]["metric"]["min_delta"] = json!(0);
    assert!(verify(&input).is_none());
    input["criterion"] = Value::Null;
    assert!(verify(&input).is_none());
}

#[test]
fn original_identity_only_request_still_returns_exact_status() {
    let mut input = request();
    input.as_object_mut().unwrap().remove("criterion");
    assert_eq!(verify(&input), Some(json!({"status":"ok"})));
}
