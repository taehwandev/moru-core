//! owner: pure exhaustive-scope worktree porcelain parsing, merged-branch projection, and pending manifest batch selection.
//! allowed imports: PythonText, serde_json and std::collections::BTreeSet.
//! forbidden imports: filesystem, git/process execution, network, protected-branch or cleanup policy, and manifest persistence.
//! callers/tests: scripts/agent_exhaustive_scope.py and tests/test_exhaustive_scope_native_callers.py.
//! verification: bounded DTO guards, Python-parity line/whitespace rules, deterministic ordering, and unit tests.
use crate::python_text::PythonText;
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
    let legacy = payload.get("porcelain_lf");
    if let Some(listing) = payload.get("porcelain_z").or(legacy) {
        let raw = listing.as_str()?;
        let separator = if legacy.is_some() { "\n\n" } else { "\0\0" };
        if payload.as_object()?.len() != 1
            || raw.len() > MAX_STDOUT_BYTES
            || !raw.ends_with(separator)
            || (legacy.is_some() && raw.contains('\0'))
        {
            return None;
        }
        let mut linked = BTreeSet::new();
        for (index, record) in raw.split_terminator(separator).enumerate() {
            let record = record.strip_prefix("worktree ")?;
            let path = if legacy.is_none() {
                record.split('\0').next()?
            } else if index == 0 {
                record // The primary checkout may be bare.
            } else {
                record.rsplit_once("\nHEAD ")?.0
            };
            if index >= MAX_ENTRIES || path.is_empty() {
                return None;
            }
            if index != 0 {
                linked.insert(path);
            }
        }
        return Some(json!({"worktrees": linked.into_iter().collect::<Vec<_>>() }));
    }
    let stdout = bounded_stdout(payload)?;
    let mut line_count = 0usize;
    let mut paths = Vec::new();
    for line in PythonText::splitlines(stdout) {
        line_count += 1;
        if line_count > MAX_LINES {
            return None;
        }
        if let Some(rest) = line.strip_prefix("worktree ") {
            paths.push(rest.trim_matches(PythonText::whitespace));
        }
    }
    if paths.len() <= 1 {
        return Some(json!({ "worktrees": [] }));
    }
    let linked: BTreeSet<&str> = paths.into_iter().skip(1).collect();
    Some(json!({ "worktrees": linked.into_iter().collect::<Vec<_>>() }))
}

fn merged_branches(payload: &Value) -> Option<Value> {
    let marked = payload.get("branch_lines");
    if let Some(listing) = payload.get("merged_z").or(marked) {
        let raw = listing.as_str()?;
        if payload.as_object()?.len() != 1
            || raw.len() > MAX_STDOUT_BYTES
            || (marked.is_none() && !raw.ends_with("\0\n"))
        {
            return None;
        }
        let mut branches = BTreeSet::new();
        let separator = if marked.is_some() { "\n" } else { "\0\n" };
        for (index, line) in raw.split_terminator(separator).enumerate() {
            if index >= MAX_LINES || line.contains(['\0', '\r', '\n']) {
                return None;
            }
            // Old Git marks checked-out branches in the first two columns.
            // The ref itself may start with '+' or contain Unicode whitespace.
            let name = if marked.is_some() {
                line.strip_prefix("  ").unwrap_or_default()
            } else {
                line
            };
            if !name.is_empty() {
                branches.insert(name);
            }
        }
        return Some(json!({"branches": branches.into_iter().collect::<Vec<_>>() }));
    }
    let stdout = bounded_stdout(payload)?;
    let mut line_count = 0usize;
    let mut branches = BTreeSet::new();
    for raw in PythonText::splitlines(stdout) {
        line_count += 1;
        if line_count > MAX_LINES {
            return None;
        }
        let line = raw.trim_matches(PythonText::whitespace);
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
    (stdout.len() <= MAX_STDOUT_BYTES).then_some(stdout)
}

#[cfg(test)]
mod tests {
    use super::decide;
    use serde_json::json;

    #[test]
    fn legacy_worktree_blocks_keep_whitespace_until_head() {
        let op = "exhaustive-worktree-porcelain";
        let raw = "worktree /main\nbare\n\nworktree /a \nHEAD 123\ndetached\n\nworktree /a\nHEAD abc\n\nworktree /한글\u{2028}line\nbreak\nHEAD xyz\n\n";
        assert_eq!(
            decide(op, &json!({"porcelain_lf":raw})),
            Some(json!({"worktrees":["/a", "/a ", "/한글\u{2028}line\nbreak"]}))
        );
        assert!(decide(
            op,
            &json!({"porcelain_lf":format!("{raw}worktree /missing\n\n")})
        )
        .is_none());
        assert!(decide(op, &json!({"porcelain_lf":raw,"stdout":raw})).is_none());
    }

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
            Some(json!({"worktrees":["/b"]}))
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
    fn nul_delimited_worktrees_keep_exact_names_and_ignore_embedded_headers() {
        let raw = concat!(
            "worktree /primary\0HEAD abc\0\0",
            "worktree /path \0locked detail\nworktree /fake\0\0",
            "worktree /path\0\0",
            "worktree /path \0\0",
            "worktree /가\r\n나\u{2028}다\0detached\0\0",
        );
        let operation = "exhaustive-worktree-porcelain";
        assert_eq!(
            decide(operation, &json!({"porcelain_z":raw})),
            Some(json!({"worktrees":["/path", "/path ", "/가\r\n나\u{2028}다"]}))
        );
        for bad in ["worktree /path\0", "HEAD abc\0\0", "worktree \0\0"] {
            assert!(decide(operation, &json!({"porcelain_z":bad})).is_none());
        }
        assert!(decide(operation, &json!({"porcelain_z":raw,"stdout":raw})).is_none());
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
            Some(json!({"branches":["a","b"]}))
        );
    }

    #[test]
    fn marked_branches_only_remove_git_marker_columns() {
        let op = "exhaustive-merged-branches";
        let text = "* main\n+ busy\n  +name\n  split\u{2028}name\n  z\u{a0}\n  z\n  z";
        assert_eq!(
            decide(op, &json!({"branch_lines": text})),
            Some(json!({"branches": ["+name", "split\u{2028}name", "z", "z\u{a0}"]}))
        );
        for bad in [
            json!({"branch_lines": "  a\0b\n"}),
            json!({"branch_lines": text, "merged_z": "a\0\n"}),
            json!({"branch_lines": "\n".repeat(super::MAX_LINES+1)}),
        ] {
            assert!(decide(op, &bad).is_none());
        }
    }

    #[test]
    fn raw_merged_names_preserve_plus_unicode_whitespace_and_order() {
        let operation = "exhaustive-merged-branches";
        let raw = "\0\nz\u{a0}\0\nz\0\n+kept\0\nsplit\u{2028}name\0\nmain\0\nz\0\n\0\n";
        assert_eq!(
            decide(operation, &json!({"merged_z":raw})),
            Some(json!({"branches":["+kept", "main", "split\u{2028}name", "z", "z\u{a0}"]}))
        );
        for bad in ["a\0", "a\0b\0\n", "a\nb\0\n", "a\rb\0\n"] {
            assert!(decide(operation, &json!({"merged_z":bad})).is_none());
        }
        assert!(decide(operation, &json!({"merged_z":raw, "stdout":raw})).is_none());
    }

    #[test]
    fn unicode_separators_preserve_primary_and_active_exclusions() {
        assert_eq!(
            decide(
                "exhaustive-worktree-porcelain",
                &json!({"stdout":
                "worktree /root\r\nworktree /한글\u{1f}\u{2028}worktree /a\u{1c}worktree /a"})
            ),
            Some(json!({"worktrees":["/a","/한글"]}))
        );
        assert_eq!(
            decide(
                "exhaustive-merged-branches",
                &json!({"stdout":
                "* main\u{b}+ active\u{2029}\u{1f}topic\u{1f}\r\nother"})
            ),
            Some(json!({"branches":["other","topic"]}))
        );
        let full = "a\u{85}".repeat(super::MAX_LINES);
        assert!(decide("exhaustive-merged-branches", &json!({"stdout":full})).is_some());
        assert!(decide("exhaustive-merged-branches", &json!({"stdout":full + "b"})).is_none());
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
