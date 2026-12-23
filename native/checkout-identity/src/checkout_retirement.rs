//! owner: local checkout retirement readback and archive previews; allowed imports: serde_json, std;
//! forbidden imports: Git writes, process control; callers/tests: completion probe, retirement tests;
//! verification: exact path, local ref and locked checkout fixtures.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn inspect(input: &Value) -> Option<Value> {
    if input.get("archive_tree").is_some() {
        return archive_matches(input);
    }
    let path = input["path"].as_str()?;
    let branch = input["branch"].as_str()?;
    let listing = input["listing"].as_str()?;
    let refs = input["refs"].as_str()?;
    let exists = input["exists"].as_bool()?;
    if !path.starts_with('/')
        || branch.is_empty()
        || !listing.starts_with("worktree ")
        || !listing.ends_with("\0\0")
    {
        return None;
    }
    let name = format!("refs/heads/{branch}");
    let field = format!("branch {name}");
    let location = format!("worktree {path}");
    let mut state = if exists || refs.lines().any(|line| line == name) {
        "remaining"
    } else {
        "absent"
    };
    for block in listing.split_terminator("\0\0") {
        let mut fields = block.split('\0');
        let here = fields.next()? == location;
        let attached = fields.clone().any(|f| f == field);
        if here || attached {
            if !here
                || !attached
                || !exists
                || state == "attached"
                || fields.any(|f| f.starts_with("locked") || f.starts_with("prunable"))
            {
                return Some(json!({"value": "blocked"}));
            }
            state = "attached";
        }
    }
    Some(json!({"value": state}))
}

// Compare Git's existing object IDs only. The caller owns the dry-run verdict.
fn archive_matches(input: &Value) -> Option<Value> {
    let tree = input.get("archive_tree")?.as_str()?;
    let oids = input.get("oids")?.as_array()?;
    if input.as_object()?.len() != 2 || tree.len() > 1024 * 1024 || !(4..=128).contains(&oids.len())
    {
        return None;
    }
    let width = oids.first()?.as_str()?.len();
    if !matches!(width, 40 | 64) || (!tree.is_empty() && !tree.ends_with('\0')) {
        return None;
    }
    let valid = |oid: &str| {
        oid.len() == width && oid.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    };
    let mut blobs = HashSet::new();
    for row in tree.split_terminator('\0') {
        let (metadata, path) = row.split_once('\t')?;
        let mut fields = metadata.split(' ');
        let (mode, kind, oid) = (fields.next()?, fields.next()?, fields.next()?);
        if fields.next().is_some()
            || path.is_empty()
            || !valid(oid)
            || !matches!(
                (mode, kind),
                ("100644" | "100755" | "120000", "blob") | ("160000", "commit")
            )
        {
            return None;
        }
        blobs.insert(oid);
    }
    let mut matches = Vec::with_capacity(oids.len());
    for oid in oids {
        let oid = oid.as_str()?;
        if !valid(oid) {
            return None;
        }
        matches.push(blobs.contains(oid));
    }
    Some(json!({"oids": oids, "matches": matches}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_matches_in_request_order_including_duplicates_and_unusual_paths() {
        for width in [40, 64] {
            let present = "a".repeat(width);
            let absent = "b".repeat(width);
            let request = json!({
                "archive_tree": format!("100644 blob {present}\tfile\twith\nnewline\0"),
                "oids": [absent, present, present, absent],
            });
            let reply = inspect(&request).unwrap();
            assert_eq!(reply["oids"], request["oids"]);
            assert_eq!(reply["matches"], json!([false, true, true, false]));
        }
    }

    #[test]
    fn preview_declines_malformed_tree_and_mixed_object_formats() {
        let oid = "a".repeat(40);
        let mut request = json!({"archive_tree": "missing terminator", "oids": vec![&oid; 4]});
        assert!(inspect(&request).is_none());
        request["archive_tree"] = json!(format!("100644 blob {oid}\tfile\0"));
        request["oids"][1] = json!("b".repeat(64));
        assert!(inspect(&request).is_none());
        request["oids"] = json!(vec![&oid; 129]);
        assert!(inspect(&request).is_none());
    }

    #[test]
    fn retirement_requires_both_absences() {
        let mut data = json!({"path": "/task", "branch": "topic", "exists": false,
            "listing": "worktree /main\0branch refs/heads/main\0\0", "refs": "refs/heads/topic-old\n"});
        assert_eq!(inspect(&data).unwrap()["value"], "absent");
        data["refs"] = json!("refs/heads/topic\n");
        assert_eq!(inspect(&data).unwrap()["value"], "remaining");
        data["exists"] = json!(true);
        data["listing"] = json!("worktree /task\0branch refs/heads/topic\0\0");
        assert_eq!(inspect(&data).unwrap()["value"], "attached");
        data["listing"] = json!("worktree /task\0branch refs/heads/topic\0locked\0\0");
        assert_eq!(inspect(&data).unwrap()["value"], "blocked");
    }
}
