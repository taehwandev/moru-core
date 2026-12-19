//! Owner: immediate workspace project discovery for status trends.
//! Allowed: read-only filesystem metadata, DiscoveryFs and JSON.
//! Forbidden: recursive scans, state reads, Git, and writes.
//! Callers/tests: completion_process and status trend discovery parity.
use super::status_trend_run_files::projection_budget::ProjectionBudget;
use crate::discovery_fs::DiscoveryFs;
use serde_json::{json, Value};
use std::{fs, path::Path};

const MAX_ENTRIES: usize = 4096;
const MAX_RESULT_BYTES: usize = 512 * 1024;

pub(crate) fn discover(request: &Value) -> Option<Value> {
    let root = request.get("root")?.as_str()?;
    if !root.starts_with('/') || root.starts_with("//") || root.contains('\0') {
        return None;
    }
    let root = Path::new(root);
    if !metadata(root)?.is_some_and(|entry| entry.is_dir()) {
        return Some(json!({"projects": []}));
    }

    let mut children = Vec::new();
    for entry in fs::read_dir(root).ok()? {
        if children.len() == MAX_ENTRIES {
            return None;
        }
        children.push(entry.ok()?.file_name().into_string().ok()?);
    }
    children.sort_unstable();

    let mut projects = Vec::new();
    let mut budget = ProjectionBudget::new(MAX_RESULT_BYTES);
    for name in children {
        let child = root.join(name);
        if !metadata(&child)?.is_some_and(|entry| entry.is_dir()) {
            continue;
        }
        let state = child.join(".moru");
        if !metadata(&state.join("runs"))?.is_some_and(|entry| entry.is_dir())
            && !metadata(&state.join("run-registry.json"))?.is_some_and(|entry| entry.is_file())
        {
            continue;
        }
        // Resolve after sorting, preserving distinct aliases of one checkout.
        let resolved = DiscoveryFs::resolve(&child)?;
        let path = Value::String(resolved.into_os_string().into_string().ok()?);
        budget.reserve_row(&path)?;
        projects.push(path);
    }
    let mut result = json!({});
    result["projects"] = Value::Array(projects);
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn project_aliases_each_consume_the_escaped_path_and_separator() {
        let path = Value::String("/한글/a\n\"b\\c".into());
        let cost = serde_json::to_vec(&path).unwrap().len() + 1;
        let mut budget = ProjectionBudget::new(cost * 2);
        assert!(budget.reserve_row(&path).is_some());
        assert!(budget.reserve_row(&path).is_some());
        assert!(budget.reserve_row(&path).is_none());
        assert!(ProjectionBudget::new(cost - 1).reserve_row(&path).is_none());
    }
}

fn metadata(path: &Path) -> Option<Option<fs::Metadata>> {
    match fs::metadata(path) {
        Ok(metadata) => Some(Some(metadata)),
        Err(error)
            if matches!(
                error.raw_os_error(),
                Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)
            ) =>
        {
            Some(None)
        }
        Err(_) => None,
    }
}
