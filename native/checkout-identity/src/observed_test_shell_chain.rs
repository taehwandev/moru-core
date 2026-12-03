//! Owner: observed shell-exit masking policy over prepared segment flags.
//! Allowed: serde_json. Forbidden: shell parsing, execution, evidence writes and authority.
//! Callers/tests: is_test_or_check_command and test_observed_test_native_callers.
//! Verification: pipeline, background and list semantics with Python decline fallback.
use serde_json::{json, Value};

pub(crate) fn classify(payload: &Value) -> Option<Value> {
    let segments = payload.get("segments")?.as_array()?;
    if segments.is_empty() || segments.len() > 128 {
        return None;
    }
    let last = segments
        .iter()
        .rposition(|segment| segment.get("nonempty").and_then(Value::as_bool) == Some(true));
    let mut pipefail = false;
    let mut eligible = false;
    for (index, segment) in segments.iter().enumerate() {
        pipefail |= segment.get("pipefail")?.as_bool()?;
        if !segment.get("test")?.as_bool()? {
            continue;
        }
        let operator = segment.get("operator")?.as_str()?;
        let masked = match operator {
            "||" | "&" => true,
            ";" => last.is_some_and(|end| end > index),
            "|" => !pipefail,
            "" | "&&" => false,
            _ => return None,
        };
        if masked {
            return Some(json!({"eligible": false}));
        }
        eligible = true;
    }
    Some(json!({"eligible": eligible}))
}
