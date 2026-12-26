//! owner: work-card read-only fallback admission; allowed imports: serde_json;
//! forbidden imports: filesystem, SQLite, environment, subprocesses;
//! callers/tests: agent_work_cards.py, test_agent_work_cards_policy_native.py;
//! verification: rustfmt and focused work-card tests.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 2 {
        return None;
    }
    let linked = payload.get("directory_symlink")?.as_bool()?;
    let file = payload.get("database_file")?.as_bool()?;
    if linked || !file {
        return Some(json!({"open": false}));
    }
    Some(json!({
        "open": true,
        "primary": "?mode=ro",
        "version_error_retry": "?mode=ro&immutable=1"
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_regular_store_gets_read_only_options() {
        for (linked, file) in [(true, true), (true, false), (false, false)] {
            let row = json!({"directory_symlink":linked,"database_file":file});
            assert_eq!(plan(&row), Some(json!({"open":false})));
        }
        let mut row = json!({"directory_symlink":false,"database_file":true});
        assert_eq!(plan(&row).unwrap()["primary"], "?mode=ro");
        row["database_file"] = json!(1);
        assert!(plan(&row).is_none());
    }
}
