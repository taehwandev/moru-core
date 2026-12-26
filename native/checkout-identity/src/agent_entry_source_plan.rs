//! owner: fallback discovery source admission and base scores; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_project_discovery.py, test_agent_entry_phase2_native.py;
//! verification: rustfmt and entry discovery tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let cwd = fields.get("has_cwd")?.as_bool()?;
    let slug = fields.get("explicit_slug")?.as_bool()?;
    let matched = fields.get("cwd_matches")?.as_bool()?;
    Some(json!({
        "request_path": [130, "explicit path in request"],
        "registry": [120, "registry alias or project name matched request"],
        "cwd": (cwd && (!slug || matched)).then_some((65, "current working directory is inside a project")),
        "marker": [35, "project marker found under configured search root"],
        "name": [100, "project name matched request under configured search root"],
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unrelated_slug_excludes_cwd() {
        let mut input = json!({"has_cwd":true,"explicit_slug":true,"cwd_matches":false});
        assert!(plan(&input).unwrap()["cwd"].is_null());
        input["cwd_matches"] = json!(true);
        assert_eq!(plan(&input).unwrap()["cwd"][0], 65);
        input["has_cwd"] = json!(1);
        assert!(plan(&input).is_none());
    }
}
