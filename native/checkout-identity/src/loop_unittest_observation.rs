//! owner: validation of the observed unittest result for a loop check;
//! allowed imports: typed JSON; forbidden imports: runner execution, filesystem, state and provider I/O;
//! callers/tests: LoopCheck.run via the guarded completion probe;
//! verification: typed exit/test counts and passing status require observed tests.

use serde_json::{json, Value};

pub(super) fn verify(payload: &Value) -> Option<Value> {
    let observation = payload.as_object()?;
    if observation.len() != 3 {
        return None;
    }
    let exit = observation.get("exit")?.as_i64()?;
    let tests = observation.get("tests")?.as_u64()?;
    let reported_pass = observation.get("passed")?.as_bool()?;
    Some(json!({"passed": exit == 0 && tests > 0 && reported_pass}))
}
