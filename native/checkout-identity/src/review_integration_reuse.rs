//! owner: cross-worktree committed review reuse porcelain parsing and snapshot eligibility matching.
//! allowed imports: serde_json, std::collections::BTreeMap.
//! forbidden imports: filesystem, git/process execution, gate mutation, and external services.
//! callers/tests: scripts/agent_review_integration_reuse.py and focused reuse tests.
//! verification: 64-worktree bound, exact head/scope/paths/remaining-field matching, and inline tests.

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const MAX_WORKTREES: usize = 64;
const MAX_PORCELAIN_BYTES: usize = 256 * 1024;
const IGNORED_KEYS: [&str; 5] = ["project", "head", "scope", "paths", "base"];

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let map = payload.as_object()?;
    let mode = map.get("mode")?.as_str()?;
    match mode {
        "parse-worktrees" => parse_worktrees(map),
        "match-snapshots" => match_snapshots(map),
        _ => None,
    }
}

fn parse_worktrees(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let porcelain = map.get("porcelain")?.as_str()?;
    if porcelain.len() > MAX_PORCELAIN_BYTES {
        return None;
    }
    let mut roots = Vec::new();
    for part in porcelain.split('\0') {
        if let Some(rest) = part.strip_prefix("worktree ") {
            roots.push(rest);
            if roots.len() > MAX_WORKTREES {
                return Some(json!({"too_many": true, "roots": []}));
            }
        }
    }
    Some(json!({"too_many": false, "roots": roots}))
}

fn sorted_strings(value: &Value) -> Option<Vec<&str>> {
    let mut out = match value {
        Value::Array(arr) => {
            let mut v = Vec::with_capacity(arr.len());
            for item in arr {
                v.push(item.as_str()?);
            }
            v
        }
        Value::Object(map) => map.keys().map(String::as_str).collect(),
        _ => return None,
    };
    out.sort_unstable();
    Some(out)
}

fn remaining_fields(obj: &Map<String, Value>) -> BTreeMap<&str, &Value> {
    let mut out = BTreeMap::new();
    for (k, v) in obj {
        if !IGNORED_KEYS.contains(&k.as_str()) {
            out.insert(k.as_str(), v);
        }
    }
    out
}

fn snapshot_matches(
    root: &str,
    snapshot: &Map<String, Value>,
    current: &Map<String, Value>,
) -> bool {
    if snapshot.get("project").and_then(Value::as_str) != Some(root) {
        return false;
    }
    if snapshot.get("scope").and_then(Value::as_str) != Some("working-tree") {
        return false;
    }
    let Some(base) = current.get("base") else {
        return false;
    };
    if snapshot.get("head") != Some(base) {
        return false;
    }
    if let Some(paths_val) = snapshot.get("paths") {
        let nonempty = match paths_val {
            Value::Null => false,
            Value::Array(a) => !a.is_empty(),
            _ => return false,
        };
        if nonempty {
            let Some(snap_paths) = sorted_strings(paths_val) else {
                return false;
            };
            let Some(cur_files) = current.get("files").and_then(sorted_strings) else {
                return false;
            };
            if snap_paths != cur_files {
                return false;
            }
        }
    }
    remaining_fields(snapshot) == remaining_fields(current)
}

fn match_snapshots(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 3 {
        return None;
    }
    let current = map.get("current")?.as_object()?;
    let candidates = map.get("candidates")?.as_array()?;
    if candidates.len() > MAX_WORKTREES {
        return None;
    }
    let mut matched_indices = Vec::new();
    for (index, item) in candidates.iter().enumerate() {
        let obj = item.as_object()?;
        let root = obj.get("root")?.as_str()?;
        let Some(snapshot) = obj.get("snapshot").and_then(Value::as_object) else {
            continue;
        };
        if snapshot_matches(root, snapshot, current) {
            matched_indices.push(index);
        }
    }
    Some(json!({"matched_indices": matched_indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_worktrees_and_matches_exact_snapshots() {
        let parsed = evaluate(
            &json!({"mode": "parse-worktrees", "porcelain": "worktree /a\0HEAD 1\0\0worktree /b\0"}),
        )
        .unwrap();
        assert_eq!(parsed, json!({"too_many": false, "roots": ["/a", "/b"]}));

        let files = json!({"b.py": {"sha256": "b"}, "a.py": {"sha256": "a"}});
        let current = json!({"base": "sha1", "files": files, "rules_sha256": "r1"});
        let candidates = json!([
            {"root": "/a", "snapshot": {"project": "/a", "scope": "working-tree", "head": "sha1", "paths": ["a.py"], "files": files, "rules_sha256": "r1"}},
            {"root": "/b", "snapshot": {"project": "/b", "scope": "working-tree", "head": "sha1", "paths": ["a.py", "b.py"], "files": files, "rules_sha256": "r1"}},
            {"root": "/c", "snapshot": {"project": "/c", "scope": "working-tree", "head": "sha1", "paths": [], "files": files, "rules_sha256": "r1"}},
            {"root": "/d", "snapshot": {"project": "/d", "scope": "working-tree", "head": "sha1", "paths": [], "rules_sha256": "r1"}},
        ]);
        let matched = evaluate(
            &json!({"mode": "match-snapshots", "current": current, "candidates": candidates}),
        )
        .unwrap();
        assert_eq!(matched, json!({"matched_indices": [1, 2]}));
    }
}
