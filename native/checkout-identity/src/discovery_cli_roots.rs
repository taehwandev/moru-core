//! owner: project-discover explicit search root planning; allowed imports: std collections, serde_json;
//! forbidden imports: filesystem, process control, environment;
//! callers/tests: project-discover.py, test_project_discover_policy_native;
//! verification: discovery unit tests and rustfmt.

use serde_json::{json, Value};
use std::collections::HashSet;

// Match PurePosixPath without resolving symlinks, expanding '~' or collapsing '..'.
fn lexical_root(raw: &str) -> String {
    let prefix = if raw.starts_with("//") && !raw.starts_with("///") {
        "//"
    } else if raw.starts_with('/') {
        "/"
    } else {
        ""
    };
    let parts: Vec<_> = raw.split('/').filter(|s| !matches!(*s, "" | ".")).collect();
    if prefix.is_empty() && parts.is_empty() {
        return ".".into();
    }
    format!("{prefix}{}", parts.join("/"))
}

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 3 {
        return None;
    }
    let include = fields.get("include")?.as_bool()?;
    let exclude = fields.get("exclude")?.as_bool()?;
    let mut seen = HashSet::new();
    let mut roots = Vec::new();
    for value in fields.get("roots")?.as_array()? {
        let root = lexical_root(value.as_str()?);
        if seen.insert(root.clone()) {
            roots.push(root);
        }
    }
    Some(json!({"roots": roots, "include_defaults": include && !exclude}))
}
