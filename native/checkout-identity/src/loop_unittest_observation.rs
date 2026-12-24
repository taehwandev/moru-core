//! owner: validation of the observed unittest result for a loop check;
//! allowed imports: typed JSON; forbidden imports: runner execution, filesystem, state and provider I/O;
//! callers/tests: LoopCheck.run via the guarded completion probe;
//! verification: typed exit/test counts and passing status require observed tests.

use serde_json::{json, Value};

pub(super) fn verify(payload: &Value) -> Option<Value> {
    if let Some(pair) = payload.get("observations") {
        if payload.as_object()?.len() != 1 {
            return None;
        }
        let [regression, goal] = pair.as_array()?.as_slice() else {
            return None;
        };
        return Some(json!({"passed": [passed(regression)?, passed(goal)?]}));
    }
    Some(json!({"passed": passed(payload)?}))
}

fn passed(payload: &Value) -> Option<bool> {
    let observation = payload.as_object()?;
    if observation.len() != 3 {
        return None;
    }
    let exit = observation.get("exit")?.as_i64()?;
    let tests = observation.get("tests")?.as_u64()?;
    let reported_pass = observation.get("passed")?.as_bool()?;
    Some(exit == 0 && tests > 0 && reported_pass)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairs_match_single_observations_in_order() {
        let green = json!({"exit": 0, "tests": 2, "passed": true});
        assert_eq!(verify(&green), Some(json!({"passed": true})));
        for failed in [
            json!({"exit": 0, "tests": 0, "passed": true}),
            json!({"exit": 1, "tests": 3, "passed": true}),
            json!({"exit": 0, "tests": 1, "passed": false}),
        ] {
            assert_eq!(verify(&failed), Some(json!({"passed": false})));
            assert_eq!(
                verify(&json!({"observations": [green, failed]})),
                Some(json!({"passed": [true, false]}))
            );
            assert_eq!(
                verify(&json!({"observations": [failed, green]})),
                Some(json!({"passed": [false, true]}))
            );
        }
    }

    #[test]
    fn malformed_or_partial_pairs_decline_as_a_unit() {
        let row = json!({"exit": 0, "tests": 1, "passed": true});
        for payload in [
            json!({"observations": [row]}),
            json!({"observations": [row, row, row]}),
            json!({"observations": [row, row], "extra": 0}),
            json!({"observations": [row, {"exit": 0, "tests": -1, "passed": true}]}),
            json!({"observations": [{"exit": 0, "tests": 1, "passed": 1}, row]}),
            json!({"observations": [row, {"observations": [row, row]}]}),
        ] {
            assert!(verify(&payload).is_none());
        }
    }
}
