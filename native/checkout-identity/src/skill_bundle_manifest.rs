// owner: flat skill bundle source manifest admission; allowed imports: serde_json, std::path, skill_bundle_target::layout;
// forbidden imports: filesystem, subprocesses, network; callers/tests: completion_process.rs, test_migrate_skill_bundles_policy_native.py;
// verification: manifest parity and malformed source controls.
use super::skill_bundle_target::layout;
use serde_json::{json, Value};
use std::path::Path;

pub(super) fn validate(payload: &Value) -> Option<Value> {
    let sources = payload.get("sources")?.as_array()?;
    for source in sources {
        let name = source.as_str()?;
        if name.contains('\0')
            || name
                .split('/')
                .any(|part| matches!(part, "" | "." | ".." | "skills"))
        {
            return Some(json!({"valid": false}));
        }
        // Python's suffix rules for dot-only stems differ from the layout guard.
        if matches!(name.rsplit('/').next()?, "..md" | "...md") {
            return None;
        }
        if layout::bundle_paths(Path::new(name)).is_none() {
            return Some(json!({"valid": false}));
        }
    }
    Some(json!({"valid": true}))
}
