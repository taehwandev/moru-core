//! Owner: bounded HQ continuation graph traversal. Allowed imports: serde_json, std.
//! Forbidden imports: files, mutation, archive authorization, network.
//! Callers/tests: completion_process and test_agent_hq_archive. Verification: witness replay.
use serde_json::{json, Value};
use std::collections::VecDeque;

// Vertices 0..count are candidates. All ineligible endpoints share the
// sentinel count. Each discovery edge proves why one more item must stay.
pub(super) fn witness(payload: &Value) -> Option<Value> {
    let count = usize::try_from(payload.get("count")?.as_u64()?).ok()?;
    let links = payload.get("links")?.as_array()?;
    if count > 16384 || links.len() > 32768 {
        return None;
    }
    let mut neighbors = vec![Vec::new(); count + 1];
    for (index, link) in links.iter().enumerate() {
        let [a, b] = link.as_array()?.as_slice() else {
            return None;
        };
        let a = usize::try_from(a.as_u64()?).ok()?;
        let b = usize::try_from(b.as_u64()?).ok()?;
        if a > count || b > count {
            return None;
        }
        // Self-links, including two ineligible endpoints, can never prove
        // a removal. Keep subsequent witness indices in the original array.
        if a == b {
            continue;
        }
        neighbors[a].push((b, index));
        neighbors[b].push((a, index));
    }
    let mut seen = vec![false; count + 1];
    seen[count] = true;
    let mut queue = VecDeque::from([count]);
    let mut edges = Vec::new();
    while let Some(node) = queue.pop_front() {
        for &(other, index) in &neighbors[node] {
            if !seen[other] {
                seen[other] = true;
                edges.push(index);
                queue.push_back(other);
            }
        }
    }
    Some(json!({"edges":edges}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn propagate_from_unknown_and_keep_disconnected_cycles() {
        let links = json!([
            [0, 1],
            [1, 2],
            [2, 5],
            [1, 0],
            [3, 4],
            [4, 3],
            [2, 2],
            [5, 5]
        ]);
        assert_eq!(
            witness(&json!({"count":5,"links":links})),
            Some(json!({"edges":[2,1,0]}))
        );
        assert_eq!(
            witness(&json!({"count":2,"links":[[0,1]]})),
            Some(json!({"edges":[]}))
        );
    }

    #[test]
    fn skipped_self_links_preserve_original_indices() {
        let links = json!([[3, 3], [0, 1], [1, 1], [1, 2], [3, 3], [3, 2]]);
        assert_eq!(
            witness(&json!({"count":3,"links":links})),
            Some(json!({"edges":[5,3,1]}))
        );
    }

    #[test]
    fn decline_invalid_or_excessive_graphs() {
        for edge in [
            json!([0, 3]),
            json!([3, 0]),
            json!([3, 3]),
            json!([true, 1]),
            json!([0]),
            json!([-1, 0]),
        ] {
            assert!(witness(&json!({"count":2,"links":[edge]})).is_none());
        }
        assert!(witness(&json!({"count":16385,"links":[]})).is_none());
        let links = vec![[0, 0]; 32769];
        assert!(witness(&json!({"count":0,"links":links})).is_none());
    }
}
