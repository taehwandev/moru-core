//! owner: content-free offline trace CLI rendering.
//! allowed imports: serde_json and BehaviorReview::python_spacing.
//! forbidden imports: files, subprocesses, environment and providers.
//! callers/tests: completion_process, agent_behavior_trace and trace policy tests.
//! verification: focused Python byte parity tests and rustfmt.

use crate::behavior_review::BehaviorReview;
use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let provider = payload.get("provider")?.as_str()?;
    let id = payload.get("case_id")?.as_str()?;
    let kinds = payload.get("kinds")?.as_array()?;
    let status = payload.get("status")?.as_str()?;
    if payload.as_object()?.len() != 4
        || !matches!(provider, "codex" | "claude" | "agy")
        || !(1..=80).contains(&id.len())
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        || !matches!(status, "ok" | "blocked" | "needs_inspection")
        || kinds.len() >= 2048
    {
        return None;
    }
    let mut events = Vec::with_capacity(kinds.len() + 1);
    for kind in kinds {
        let label = kind.as_str()?;
        if label == "final"
            || label.is_empty()
            || !label.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
        {
            return None;
        }
        events.push(json!({"kind": label}));
    }
    events.push(json!({"kind":"final","status":status}));
    let trace =
        json!({"schema_version":1,"runs":[{"provider":provider,"case_id":id,"events":events}]});
    let text = String::from_utf8(BehaviorReview::python_spacing(&trace).ok()?).ok()?;
    Some(json!({"text":text}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_spacing_and_rejects_early_final() {
        let mut input = json!({"provider":"agy","case_id":"c","kinds":[],"status":"ok"});
        assert_eq!(
            render(&input).unwrap()["text"],
            r#"{"schema_version": 1, "runs": [{"provider": "agy", "case_id": "c", "events": [{"kind": "final", "status": "ok"}]}]}"#
        );
        input["kinds"] = json!(["final"]);
        assert!(render(&input).is_none());
    }
}
