//! Owner: app worker executable availability. Allowed imports: std, libc, serde_json.
//! Forbidden: spawning helpers, opening app sessions, state writes or lifecycle policy.
//! Callers/tests: completion probe dispatch, test_agent_app_worker, local Rust fixtures.
//! Verification: candidate order, regular executable files, and Python decline.

use super::worker_executable::executable;
use serde_json::{json, Value};
use std::path::Path;

pub(crate) fn availability(payload: &Value) -> Option<Value> {
    let candidates = payload.get("candidates")?.as_array()?;
    if !(1..=2).contains(&candidates.len()) {
        return None;
    }
    for candidate in candidates {
        let path = Path::new(candidate.as_str()?);
        if !path.is_absolute() {
            continue;
        }
        if executable(path)? {
            return Some(json!({"available": true}));
        }
    }
    Some(json!({"available": false}))
}
