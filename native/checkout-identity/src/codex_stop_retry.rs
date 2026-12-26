//! owner: Codex Stop retry decision and reason prefix; allowed imports: std and serde_json;
//! forbidden imports: filesystem, processes and environment;
//! callers/tests: completion_process and test_codex_stop_gate;
//! verification: focused Stop decision tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn decide(payload: &Value) -> Option<Value> {
    let active = payload.get("active")?.as_bool()?;
    let publication = payload.get("publication")?.as_bool()?;
    if payload.as_object()?.len() != 2 {
        return None;
    }
    if !active {
        return Some(json!({"action":"block","prefix":""}));
    }
    let mut prefix = String::new();
    if !publication {
        prefix.push_str("Moru Core closeout is still incomplete after one continuation. ");
    }
    prefix.push_str("The turn was stopped without reporting completion. ");
    Some(json!({"action":"incomplete","prefix":prefix}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn publication_stops_after_one_continuation() {
        assert_eq!(
            decide(&json!({"active":false,"publication":true})),
            Some(json!({"action":"block","prefix":""}))
        );
        assert_eq!(
            decide(&json!({"active":true,"publication":true})),
            Some(
                json!({"action":"incomplete","prefix":"The turn was stopped without reporting completion. "})
            )
        );
        assert_eq!(decide(&json!({"active":1,"publication":false})), None);
    }
}
