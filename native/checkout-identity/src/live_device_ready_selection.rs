//! owner: Live Device readiness selection; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, environment, clocks;
//! callers/tests: completion_process, test_live_device_policy_native;
//! verification: rustfmt and synthetic polling fixtures.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let events = payload.get("events")?.as_array()?;
    if payload.as_object()?.len() != 1 || events.len() > 4096 {
        return None;
    }
    let mut selected = None;
    for (index, event) in events.iter().enumerate() {
        let [kind, current] = event.as_array()?.as_slice() else {
            return None;
        };
        match (kind.as_str()?, current.as_bool()?) {
            ("ready" | "failed", true) => selected = Some(index),
            // Even a stale ready ends the search. A stale failure does not.
            ("preparing", _) | ("ready", false) => selected = None,
            ("failed", false) => {}
            _ => return None,
        }
    }
    Some(json!({"index": selected}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn readiness_barriers_and_strict_types() {
        let mut events = vec![json!(["ready", true]), json!(["failed", false])];
        assert_eq!(
            select(&json!({"events": events})),
            Some(json!({"index": 0}))
        );
        events.push(json!(["ready", false]));
        assert_eq!(
            select(&json!({"events": events})),
            Some(json!({"index": null}))
        );
        events.push(json!(["failed", true]));
        events.push(json!(["preparing", true]));
        assert_eq!(
            select(&json!({"events": events})),
            Some(json!({"index": null}))
        );
        events.push(json!(["ready", 1]));
        assert!(select(&json!({"events": events})).is_none());
    }
}
