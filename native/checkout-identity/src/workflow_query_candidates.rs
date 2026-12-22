//! owner: offline candidate ordering; allowed imports: serde_json and std;
//! forbidden imports: filesystem and policies; callers/tests: WorkflowQueryProcess
//! and WorkflowOfflineFileTests; verification: ignored paths and stable ordering.
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn candidates(mut payload: Value) -> Option<Vec<usize>> {
    if [
        "directories",
        "entries",
        "ignored_entries",
        "filenames",
        "entry_groups",
        "ignored_groups",
    ]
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

fn grouped_slots(value: Value) -> Option<Vec<(usize, usize)>> {
    let groups: Vec<(usize, Vec<usize>)> = serde_json::from_value(value).ok()?;
    let mut rows = Vec::new();
    for (dir, names) in groups {
        if names.is_empty() {
            return None;
        }
        // One pair per transmitted name. Do not expand paths or allocate
        // from directory IDs. Preserve duplicate and nonadjacent runs.
        rows.extend(names.into_iter().map(|name| (dir, name)));
    }
    Some(rows)
}

fn directory_order(payload: Value) -> Option<Vec<usize>> {
    let Value::Object(mut data) = payload else {
        return None;
    };
    let filenames = data.remove("filenames");
    if data.len() != 4 {
        return None;
    }
    let dirs: Vec<String> = serde_json::from_value(data.remove("directories")?).ok()?;
    let pruned: HashSet<String> = serde_json::from_value(data.remove("pruned")?).ok()?;
    if dirs.iter().collect::<HashSet<_>>().len() != dirs.len()
        || dirs.iter().any(|d| !d.is_empty() && !d.ends_with('/'))
    {
        return None;
    }
    let allowed: Vec<_> = dirs.iter().map(|dir| admitted(dir, &pruned)).collect();
    if let Some(names) = filenames {
        let names: Vec<String> = serde_json::from_value(names).ok()?;
        let (rows, ignored): (Vec<_>, HashSet<_>) =
            if let Some(groups) = data.remove("entry_groups") {
                (
                    grouped_slots(groups)?,
                    grouped_slots(data.remove("ignored_groups")?)?
                        .into_iter()
                        .collect(),
                )
            } else {
                (
                    serde_json::from_value(data.remove("entries")?).ok()?,
                    serde_json::from_value(data.remove("ignored_entries")?).ok()?,
                )
            };
        if names.iter().collect::<HashSet<_>>().len() != names.len()
            || names
                .iter()
                .any(|name| name.is_empty() || name.contains('/'))
            || rows
                .iter()
                .chain(&ignored)
                .any(|&(dir, name)| dir >= dirs.len() || name >= names.len())
        {
            return None;
        }
        let keep: Vec<_> = names.iter().map(|name| !pruned.contains(name)).collect();
        let order = (0..rows.len())
            .filter(|&i| {
                let (dir, name) = rows[i];
                allowed[dir] && keep[name] && !ignored.contains(&rows[i])
            })
            .collect();
        return Some(sort_paths(&dirs, order, |i| {
            let (dir, name) = rows[i];
            (dir, names[name].as_str())
        }));
    }
    let rows: Vec<(usize, String)> = serde_json::from_value(data.remove("entries")?).ok()?;
    let ignored: HashSet<(usize, String)> =
        serde_json::from_value(data.remove("ignored_entries")?).ok()?;
    if rows
        .iter()
        .chain(&ignored)
        .any(|(slot, name)| *slot >= dirs.len() || name.is_empty() || name.contains('/'))
    {
        return None;
    }

    let order = (0..rows.len())
        .filter(|&i| {
            let (slot, name) = &rows[i];
            allowed[*slot] && !pruned.contains(name) && !ignored.contains(&rows[i])
        })
        .collect();
    Some(sort_paths(&dirs, order, |i| {
        (rows[i].0, rows[i].1.as_str())
    }))
}

fn sort_paths<'a>(
    dirs: &[String],
    mut order: Vec<usize>,
    row: impl Fn(usize) -> (usize, &'a str),
) -> Vec<usize> {
    // A filename can sort on either side of a subdirectory. Compare the
    // complete byte sequences without expanding repeated prefixes in memory.
    order.sort_by(|&a, &b| {
        let (i, left) = row(a);
        let (j, right) = row(b);
        if i == j {
            return left.cmp(right);
        }
        dirs[i]
            .bytes()
            .chain(left.bytes())
            .cmp(dirs[j].bytes().chain(right.bytes()))
    });
    order
}

#[test]
fn directory_runs_restore_global_ordinals_before_exclusions_and_sorting() {
    use serde_json::json;
    let input = json!({
        "directories":["a/","a/b/","scripts/","","z/","x/.wikimap/"],
        "filenames":["b~.md","b.md","한.md","a.md",".."],
        "entry_groups":[[0,[0,1,2]],[1,[2]],[2,[2]],[3,[3]],[4,[2]],[0,[1,4]],[5,[2]]],
        "ignored_groups":[[0,[2]],[4,[1]]], "pruned":["..",".wikimap"]
    });
    assert_eq!(candidates(input.clone()), Some(vec![5, 1, 7, 3, 0, 6]));
    for (key, bad) in [
        ("entry_groups", json!([[0, []]])),
        ("entry_groups", json!([[0, [false]]])),
        ("entry_groups", json!([[2, [5]]])),
        ("entry_groups", json!([[6, [0]]])),
        ("ignored_groups", json!([[0, [5]]])),
        ("ignored_groups", json!([[true, [1]]])),
        ("entries", json!([])),
    ] {
        let mut value = input.clone();
        value[key] = bad;
        assert!(candidates(value).is_none());
    }
    let mut mixed = input;
    mixed.as_object_mut().unwrap().remove("ignored_groups");
    mixed["ignored_entries"] = json!([]);
    assert!(candidates(mixed).is_none());
}

#[test]
fn shared_names_still_exclude_only_exact_pairs() {
    use serde_json::json;
    let data = json!({
        "directories":["z/","a/","a/b/","scripts/","","a/.wikimap/"],
        "filenames":["한.md","b.md","b~.md","a.md",".."],
        "entries":[[0,0],[1,0],[1,1],[1,2],[2,0],[4,3],[3,0],[0,0],[1,0],[5,1],[1,4]],
        "ignored_entries":[[1,0],[4,0]],
        "pruned":[".wikimap",".."]
    });
    assert_eq!(candidates(data.clone()), Some(vec![5, 2, 4, 3, 0, 7]));
    for (key, invalid) in [
        (
            "filenames",
            json!(["한.md", "b.md", "b~.md", "한.md", ".."]),
        ),
        (
            "filenames",
            json!(["한.md", "b.md", "b~.md", "a.md", "..", "x/a.md"]),
        ),
        ("filenames", json!(null)),
        ("entries", json!([[6, 0]])),
        ("entries", json!([[3, 5]])),
        ("entries", json!([[1, "한.md"]])),
        ("ignored_entries", json!([[0, 5]])),
        ("ignored_entries", json!([[false, 0]])),
        ("raw_paths", json!([])),
    ] {
        let mut bad = data.clone();
        bad[key] = invalid;
        assert!(candidates(bad).is_none());
    }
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
