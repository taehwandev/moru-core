//! owner: literal write scope precedence; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, process; callers/tests: completion_process,
//! test_claude_pretool_scope_firewall; verification: rustfmt and firewall tests.
use serde_json::{json, Value};

fn matches(path: &str, patterns: &Value) -> Option<bool> {
    let mut found = false;
    for value in patterns.as_array()? {
        let pattern = value.as_str()?;
        if pattern.contains(['*', '?', '[']) {
            return None;
        }
        if !pattern.is_empty() {
            found |= path == pattern
                || path
                    .strip_prefix(pattern.trim_end_matches('/'))
                    .is_some_and(|rest| rest.starts_with('/'));
        }
    }
    Some(found)
}

pub(super) fn verdict(payload: &Value) -> Option<Value> {
    let path = payload.get("path")?.as_str()?;
    if payload.as_object()?.len() != 3 || payload.get("owned")?.as_array()?.is_empty() {
        return None;
    }
    let forbidden = matches(path, payload.get("forbidden")?)?;
    let owned = matches(path, payload.get("owned")?)?;
    Some(if forbidden {
        json!({"allowed":false,"code":"forbidden_scope","reason":format!("Write targets forbidden_scope: {path}")})
    } else if !owned {
        json!({"allowed":false,"code":"outside_owned_scope","reason":format!("Write falls outside worker owned_scope: {path}")})
    } else {
        json!({"allowed":true,"code":"ok","reason":"Allowed within bound scope","relative_path":path})
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn boundaries_and_precedence() {
        for (path, code) in [
            ("src/a", "ok"),
            ("src2/a", "outside_owned_scope"),
            ("src/private/a", "forbidden_scope"),
            ("src/private2", "ok"),
        ] {
            let p = json!({"path":path,"owned":["src/"],"forbidden":["src/private"]});
            assert_eq!(verdict(&p).unwrap()["code"], code);
        }
    }
}
