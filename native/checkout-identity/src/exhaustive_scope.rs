//! owner: pure exhaustive-scope worktree porcelain parsing, merged-branch projection, and pending manifest batch selection.
//! allowed imports: serde_json and std::collections::BTreeSet.
//! forbidden imports: filesystem, git/process execution, network, protected-branch or cleanup policy, and manifest persistence.
//! callers/tests: scripts/agent_exhaustive_scope.py and tests/test_exhaustive_scope_native_callers.py.
//! verification: bounded DTO guards, Python-parity line/whitespace rules, deterministic ordering, and unit tests.
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_STDOUT_BYTES: usize = 262_144;
const MAX_LINES: usize = 4_096;
const MAX_ENTRIES: usize = 4_096;
const MAX_ITEM_ID_BYTES: usize = 1_024;
const MAX_STATUS_BYTES: usize = 32;

pub(crate) fn decide(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "exhaustive-worktree-porcelain" => worktrees(payload),
        "exhaustive-merged-branches" => merged_branches(payload),
        "exhaustive-manifest-batch" => manifest_batch(payload),
        _ => None,
    }
}

fn worktrees(payload: &Value) -> Option<Value> {
    let stdout = bounded_stdout(payload)?;
    let mut line_count = 0usize;
    let mut paths = Vec::new();
    for line in stdout.lines() {
        line_count += 1;
        if line_count > MAX_LINES {
            return None;
        }
        if let Some(rest) = line.strip_prefix("worktree ") {
            paths.push(rest.trim());
        }
    }
    if paths.len() <= 1 {
        return Some(json!({ "worktrees": [] }));
    }
    let linked: BTreeSet<&str> = paths.into_iter().skip(1).collect();
    Some(json!({ "worktrees": linked.into_iter().collect::<Vec<_>>() }))
}

fn merged_branches(payload: &Value) -> Option<Value> {
    let stdout = bounded_stdout(payload)?;
    let mut line_count = 0usize;
    let mut branches = BTreeSet::new();
    for raw in stdout.lines() {
        line_count += 1;
        if line_count > MAX_LINES {
            return None;
        }
        let line = raw.trim();
        if line.is_empty() || line.starts_with('*') || line.starts_with('+') {
            continue;
        }
        branches.insert(line);
    }
    Some(json!({ "branches": branches.into_iter().collect::<Vec<_>>() }))
}

fn manifest_batch(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    if map.len() != 2 {
        return None;
    }
    let entries = map.get("entries")?.as_array()?;
    let limit = usize::try_from(map.get("limit")?.as_u64()?).ok()?;
    if entries.len() > MAX_ENTRIES || limit == 0 || limit > MAX_ENTRIES {
        return None;
    }
    let mut batch = Vec::new();
    for entry in entries {
        let pair = entry.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        let item_id = pair[0].as_str()?;
        let status = pair[1].as_str()?;
        if item_id.len() > MAX_ITEM_ID_BYTES || status.len() > MAX_STATUS_BYTES {
            return None;
        }
        if status == "unexamined" && batch.len() < limit {
            batch.push(item_id);
        }
    }
    Some(json!({ "batch": batch }))
}

fn bounded_stdout(payload: &Value) -> Option<&str> {
    let map = payload.as_object()?;
    if map.len() != 1 {
        return None;
    }
    let stdout = map.get("stdout")?.as_str()?;
    if stdout.len() > MAX_STDOUT_BYTES || !has_python_parity_lines(stdout) {
        return None;
    }
    Some(stdout)
}

fn has_python_parity_lines(text: &str) -> bool {
    let bytes = text.as_bytes();
    for (index, &byte) in bytes.iter().enumerate() {
        if byte == b'\r' && bytes.get(index + 1) != Some(&b'\n') {
            return false;
        }
    }
    !text.chars().any(|ch| {
        matches!(
            ch,
            '\u{000b}' | '\u{000c}' | '\u{001c}'
                ..='\u{001f}' | '\u{0085}' | '\u{2028}' | '\u{2029}'
        )
    })
}

#[cfg(test)]
mod tests {
    use super::decide;
    use serde_json::json;

    #[test]
    fn worktrees_excludes_primary_deduplicates_and_sorts_linked() {
        let stdout = concat!(
            "worktree /repo/primary\n",
            "HEAD 1111111\n",
            "branch refs/heads/main\n\n",
            "worktree /repo/wt-b  \n",
            "HEAD 2222222\n\n",
            "worktree /repo/wt-a\n",
            "worktree /repo/wt-b\n",
        );
        assert_eq!(
            decide(
                "exhaustive-worktree-porcelain",
                &json!({ "stdout": stdout })
            ),
            Some(json!({ "worktrees": ["/repo/wt-a", "/repo/wt-b"] }))
        );
        assert_eq!(
            decide(
                "exhaustive-worktree-porcelain",
                &json!({ "stdout": "worktree /repo/primary\n" })
            ),
            Some(json!({ "worktrees": [] }))
        );
        assert_eq!(
            decide(
                "exhaustive-worktree-porcelain",
                &json!({ "stdout": "worktree /a\rworktree /b" })
            ),
            None
        );
        assert_eq!(
            decide(
                "exhaustive-worktree-porcelain",
                &json!({ "stdout": "", "extra": 1 })
            ),
            None
        );
        assert_eq!(decide("unknown", &json!({ "stdout": stdout })), None);
    }

    #[test]
    fn merged_branches_skips_active_markers_without_encoding_protected_policy() {
        let stdout = concat!(
            "* main\n",
            "+ feat/in-worktree\n",
            "  zeta\n",
            "  master\n",
            "  alpha\n",
            "  zeta\n",
            "   \n",
        );
        assert_eq!(
            decide("exhaustive-merged-branches", &json!({ "stdout": stdout })),
            Some(json!({ "branches": ["alpha", "master", "zeta"] }))
        );
        assert_eq!(
            decide(
                "exhaustive-merged-branches",
                &json!({ "stdout": "  a\u{0085}  b" })
            ),
            None
        );
    }

    #[test]
    fn manifest_batch_preserves_order_and_enforces_bounds() {
        let entries = json!([
            ["wt-1", "verified_done"],
            ["wt-2", "blocked"],
            ["wt-3", "unexamined"],
            ["wt-4", "preserved"],
            ["wt-5", "unexamined"],
            ["wt-6", "unexamined"]
        ]);
        assert_eq!(
            decide(
                "exhaustive-manifest-batch",
                &json!({ "entries": entries, "limit": 2 })
            ),
            Some(json!({ "batch": ["wt-3", "wt-5"] }))
        );
        assert_eq!(
            decide(
                "exhaustive-manifest-batch",
                &json!({ "entries": [["wt-1", "blocked"]], "limit": 4 })
            ),
            Some(json!({ "batch": [] }))
        );
        assert_eq!(
            decide(
                "exhaustive-manifest-batch",
                &json!({ "entries": [["wt-1", "unexamined"]], "limit": 0 })
            ),
            None
        );
        assert_eq!(
            decide(
                "exhaustive-manifest-batch",
                &json!({ "entries": [["wt-1"]], "limit": 1 })
            ),
            None
        );
    }
}
