//! owner: verified skill delivery state; allowed imports: serde_json;
//! forbidden imports: Git, filesystem, subprocesses, network;
//! callers/tests: agent_skill_delivery.py, test_agent_skill_delivery.py;
//! verification: rustfmt and skill delivery and retention tests.
use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    let matched = payload.get("matched")?.as_bool()?;
    let changed = payload.get("changed")?.as_bool()?;
    let local = payload.get("local")?.as_bool()?;
    let drift = payload.get("drift")?.as_bool()?;
    let state = match (matched, changed, local, drift) {
        (true, true, _, _) => "changed_since",
        (true, false, _, _) => "integrated",
        (false, _, true, false) => "committed_here",
        _ => "unconfirmed",
    };
    Some(json!({"state": state}))
}
