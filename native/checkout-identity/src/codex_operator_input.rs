//! owner: operator answer input validation; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process and environment;
//! callers/tests: completion_process and test_codex_operator_review;
//! verification: operator review tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn validate(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let decision = payload.get("decision")?.as_str()?;
    let session = payload.get("has_session")?.as_bool()?;
    let valid_id = payload.get("valid_id")?.as_bool()?;
    let error = if !session || !matches!(decision, "approve" | "always" | "reject" | "revoke") {
        "explicit decision and current Codex session required"
    } else if !valid_id {
        "invalid operator request id"
    } else {
        ""
    };
    Some(json!({"error": error}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_error_precedes_invalid_id() {
        let mut input = json!({"decision":"approve","has_session":false,"valid_id":false});
        assert_eq!(
            validate(&input).unwrap()["error"],
            "explicit decision and current Codex session required"
        );
        input["has_session"] = json!(true);
        assert_eq!(
            validate(&input).unwrap()["error"],
            "invalid operator request id"
        );
        input["valid_id"] = json!(1);
        assert_eq!(validate(&input), None);
    }
}
