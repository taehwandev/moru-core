//! owner: pure project-discover CLI path and default-root projection.
//! allowed imports: serde_json and std; forbidden imports: filesystem, process, environment.
//! callers/tests: completion_process and test_project_discover_policy_native.
//! verification: focused Python contract tests and rustfmt.

use serde_json::{json, Value};

// Match POSIX pathlib without expanding ~, following symlinks or folding ..
fn lexical_path(raw: &str) -> String {
    let prefix = if raw.starts_with("//") && !raw.starts_with("///") {
        "//"
    } else if raw.starts_with('/') {
        "/"
    } else {
        ""
    };
    let parts = raw.split('/').filter(|s| !s.is_empty() && *s != ".");
    let path = format!("{prefix}{}", parts.collect::<Vec<_>>().join("/"));
    if path.is_empty() {
        ".".into()
    } else {
        path
    }
}

pub(super) fn project_options(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 5 {
        return None;
    }
    let cwd = lexical_path(fields.get("cwd")?.as_str()?);
    let registry = match fields.get("registry")? {
        Value::Null => None,
        Value::String(s) if s.is_empty() => None,
        value => Some(lexical_path(value.as_str()?)),
    };
    let roots = fields.get("search_roots")?.as_array()?;
    let roots = roots
        .iter()
        .map(|v| v.as_str().map(lexical_path))
        .collect::<Option<Vec<_>>>()?;
    let include = fields.get("include_default_search_roots")?.as_bool()?;
    let disable = fields.get("no_default_search_roots")?.as_bool()?;
    Some(json!({
        "cwd": cwd, "registry": registry, "search_roots": roots,
        "include_default_search_roots": include && !disable,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_root_order_and_declines_invalid_flags() {
        let mut input = json!({"cwd":"//host/./dir/", "registry":"",
            "search_roots":["", "///a", "~/../b", "/a"],
            "include_default_search_roots":true, "no_default_search_roots":true});
        assert_eq!(
            project_options(&input),
            Some(json!({"cwd":"//host/dir", "registry":null,
            "search_roots":[".", "/a", "~/../b", "/a"], "include_default_search_roots":false}))
        );
        input["no_default_search_roots"] = json!(0);
        assert_eq!(project_options(&input), None);
    }
}
