//! owner: offline candidate ordering; allowed imports: serde_json and std;
//! forbidden imports: filesystem and policies; callers/tests: WorkflowQueryProcess
//! and WorkflowOfflineFileTests; verification: ignored paths and stable ordering.
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn candidates(mut payload: Value) -> Option<Vec<usize>> {
    let (paths, pruned): (Vec<String>, Option<HashSet<String>>) =
        match (payload.get("paths"), payload.get("raw_paths")) {
            (Some(_), None) => (serde_json::from_value(payload["paths"].take()).ok()?, None),
            (None, Some(_)) => (
                serde_json::from_value(payload["raw_paths"].take()).ok()?,
                Some(serde_json::from_value(payload.get_mut("pruned")?.take()).ok()?),
            ),
            _ => return None,
        };
    let ignored: HashSet<String> =
        serde_json::from_value(payload.get_mut("ignored")?.take()).ok()?;
    let mut order: Vec<_> = (0..paths.len())
        .filter(|&i| !ignored.contains(&paths[i]))
        .filter(|&i| match &pruned {
            None => true,
            Some(excluded) => {
                let path = &paths[i];
                !path.is_empty()
                    && !path.starts_with("scripts/")
                    && !path.split('/').any(|part| excluded.contains(part))
            }
        })
        .collect();
    order.sort_by(|&a, &b| paths[a].cmp(&paths[b]));
    Some(order)
}

#[test]
fn candidate_order() {
    use serde_json::json;
    assert_eq!(
        candidates(json!({"paths":["한","z","a","a"],"ignored":["z"]})),
        Some(vec![2, 3, 0])
    );
    assert_eq!(
        candidates(
            json!({"raw_paths":["scripts/a","a/.wikimap/b","z","a","../a"],
        "pruned":["..",".wikimap"],"ignored":["z"]})
        ),
        Some(vec![3])
    );
    assert_eq!(candidates(json!({"raw_paths":[],"ignored":[]})), None);
    assert_eq!(candidates(json!({"paths":[false],"ignored":[]})), None);
}
