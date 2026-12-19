//! owner: offline candidate ordering; allowed imports: serde_json and std;
//! forbidden imports: filesystem and policies; callers/tests: WorkflowQueryProcess
//! and WorkflowOfflineFileTests; verification: ignored paths and stable ordering.
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn candidates(mut payload: Value) -> Option<Vec<usize>> {
    let paths: Vec<String> = serde_json::from_value(payload.get_mut("paths")?.take()).ok()?;
    let ignored: HashSet<String> =
        serde_json::from_value(payload.get_mut("ignored")?.take()).ok()?;
    let mut order: Vec<_> = (0..paths.len())
        .filter(|&i| !ignored.contains(&paths[i]))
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
    assert_eq!(candidates(json!({"paths":[false],"ignored":[]})), None);
}
