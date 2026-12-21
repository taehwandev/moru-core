//! owner: offline candidate ordering; allowed imports: serde_json and std;
//! forbidden imports: filesystem and policies; callers/tests: WorkflowQueryProcess
//! and WorkflowOfflineFileTests; verification: ignored paths and stable ordering.
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn candidates(mut payload: Value) -> Option<Vec<usize>> {
    if ["directories", "entries", "ignored_entries"]
        .iter()
        .any(|key| payload.get(*key).is_some())
    {
        return directory_order(payload);
    }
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
            Some(excluded) => !paths[i].is_empty() && admitted(&paths[i], excluded),
        })
        .collect();
    order.sort_by(|&a, &b| paths[a].cmp(&paths[b]));
    Some(order)
}

fn admitted(path: &str, excluded: &HashSet<String>) -> bool {
    !path.starts_with("scripts/") && !path.split('/').any(|part| excluded.contains(part))
}

fn directory_order(payload: Value) -> Option<Vec<usize>> {
    let Value::Object(mut data) = payload else {
        return None;
    };
    if data.len() != 4 {
        return None;
    }
    let dirs: Vec<String> = serde_json::from_value(data.remove("directories")?).ok()?;
    let pruned: HashSet<String> = serde_json::from_value(data.remove("pruned")?).ok()?;
    let rows: Vec<(usize, String)> = serde_json::from_value(data.remove("entries")?).ok()?;
    let ignored: HashSet<(usize, String)> =
        serde_json::from_value(data.remove("ignored_entries")?).ok()?;
    if dirs.iter().collect::<HashSet<_>>().len() != dirs.len()
        || dirs.iter().any(|d| !d.is_empty() && !d.ends_with('/'))
        || rows
            .iter()
            .chain(&ignored)
            .any(|(slot, name)| *slot >= dirs.len() || name.is_empty() || name.contains('/'))
    {
        return None;
    }

    let allowed: Vec<_> = dirs.iter().map(|dir| admitted(dir, &pruned)).collect();
    let mut order: Vec<_> = (0..rows.len())
        .filter(|&i| {
            let (slot, name) = &rows[i];
            allowed[*slot] && !pruned.contains(name) && !ignored.contains(&rows[i])
        })
        .collect();
    // A filename can sort on either side of a subdirectory. Compare the
    // complete byte sequences without expanding repeated prefixes in memory.
    order.sort_by(|&a, &b| {
        let (i, left) = &rows[a];
        let (j, right) = &rows[b];
        if i == j {
            return left.cmp(right);
        }
        dirs[*i]
            .bytes()
            .chain(left.bytes())
            .cmp(dirs[*j].bytes().chain(right.bytes()))
    });
    Some(order)
}

#[test]
fn directory_slots_keep_full_path_order_and_filter_once_per_directory() {
    use serde_json::json;
    let data = json!({
        "directories": ["z/", "", "a/", "scripts/", "x/.wikimap/", "a/b/", "../"],
        "entries": [[0,"한.md"],[1,"a.md"],[2,"b.md"],[2,"z.md"],[0,"한.md"],
                    [3,"a.md"],[4,"b.md"],[5,"c.md"],[6,"c.md"],[2,"b~.md"],[2,"skip.md"]],
        "pruned": [".wikimap",".."], "ignored_entries": [[2,"skip.md"]]
    });
    assert_eq!(candidates(data.clone()), Some(vec![1, 2, 7, 9, 3, 0, 4]));
    for (key, invalid) in [
        (
            "directories",
            json!(["z/", "", "a/", "scripts/", "z/", "a/b/", "../"]),
        ),
        ("entries", json!([[7, "a.md"]])),
        ("entries", json!([[1, "scripts/a.md"]])),
        ("ignored_entries", json!([[false, "a.md"]])),
        ("paths", json!([])),
    ] {
        let mut bad = data.clone();
        bad[key] = invalid;
        assert!(candidates(bad).is_none());
    }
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
