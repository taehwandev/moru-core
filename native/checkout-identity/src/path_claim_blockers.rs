//! owner: ordered path matches for already active foreign claims.
//! allowed imports: serde_json and std; forbidden imports: filesystem, clocks, processes, writes.
//! callers/tests: completion_process, path_claims and test_path_claims_policy_native.
//! verification: rustfmt and focused Python conflict tests.

use serde_json::{json, Value};

fn matches(path: &str, wanted: &[&str]) -> bool {
    if wanted.is_empty() {
        return false;
    }
    if path == "." || wanted.binary_search(&".").is_ok() || wanted.binary_search(&path).is_ok() {
        return true;
    }
    // Test ancestors only at slash boundaries, then seek the first possible child.
    for (i, _) in path.match_indices('/') {
        if wanted.binary_search(&&path[..i]).is_ok() {
            return true;
        }
    }
    let prefix = format!("{path}/");
    let index = wanted.partition_point(|p| *p < prefix.as_str());
    wanted
        .get(index)
        .is_some_and(|p| p.starts_with(prefix.as_str()))
}

pub(super) fn select(payload: &Value) -> Option<Value> {
    let paths = payload.get("paths")?.as_array()?;
    let requested = payload.get("wanted")?.as_array()?;
    if payload.as_object()?.len() != 2 || paths.len() > 2048 || requested.len() > 2048 {
        return None;
    }
    let mut wanted = requested
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    wanted.sort_unstable();
    let mut indices = Vec::new();
    for (i, item) in paths.iter().enumerate() {
        let path = item.as_str()?;
        if path.len() > 4096 {
            return None;
        }
        if matches(path, &wanted) {
            indices.push(i);
        }
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_matches_cover_both_directions_and_keep_duplicates() {
        let mut input =
            json!({"paths":["src", "src2", "한/x", ".", "src"], "wanted":["한","src/a"]});
        assert_eq!(select(&input), Some(json!({"indices":[0,2,3,4]})));
        input["wanted"] = json!([]);
        assert_eq!(select(&input), Some(json!({"indices":[]})));
        input["wanted"] = json!([false]);
        assert_eq!(select(&input), None);
    }
}
