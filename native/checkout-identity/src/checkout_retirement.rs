//! owner: local checkout retirement readback and previews; allowed imports: serde_json, std;
//! forbidden imports: Git writes, process control; callers/tests: completion probe, retirement tests;
//! verification: exact path, local ref and locked checkout fixtures.
use serde_json::{json, Value};
use std::{collections::HashSet, fs, os::unix::fs::MetadataExt, path::Path};

pub(super) fn inspect(input: &Value) -> Option<Value> {
    if input.get("build_index").is_some() {
        return marker_offsets(input);
    }
    if input.get("preview_mtime_root").is_some() {
        return preview_mtime(input);
    }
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

// A single stage listing covers multiple ignored directories. Index only the
// requested names, and return byte positions for independent Python checks.
fn marker_offsets(input: &Value) -> Option<Value> {
    let listing = input.get("build_index")?.as_str()?;
    let groups = input.get("markers")?.as_array()?;
    if input.as_object()?.len() != 2
        || listing.len() > 256 * 1024
        || !listing.ends_with('\0')
        || !(4..=128).contains(&groups.len())
    {
        return None;
    }
    let mut index = std::collections::HashMap::new();
    let mut remaining = 32 * 1024usize;
    for group in groups {
        let paths = group.as_array()?;
        if !(1..=4).contains(&paths.len()) {
            return None;
        }
        for path in paths {
            let name = path.as_str()?;
            if name.is_empty() || name.contains('\0') {
                return None;
            }
            if index.insert(name, None).is_none() {
                remaining = remaining.checked_sub(name.len() + 1)?;
            }
        }
    }
    let mut offset = 0usize;
    for row in listing.split_terminator('\0') {
        let (metadata, name) = row.split_once('\t')?;
        let mut fields = metadata.split(' ');
        let (mode, oid, stage) = (fields.next()?, fields.next()?, fields.next()?);
        if fields.next().is_some()
            || !matches!(oid.len(), 40 | 64)
            || !oid.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return None;
        }
        if let Some(slot) = index.get_mut(name) {
            if !matches!(mode, "100644" | "100755") || stage != "0" || slot.is_some() {
                return None;
            }
            *slot = Some(offset);
        }
        offset += row.len() + 1;
    }
    let mut offsets = Vec::with_capacity(groups.len());
    for group in groups {
        offsets.push(
            group
                .as_array()?
                .iter()
                .find_map(|path| *index.get(path.as_str()?)?)?,
        );
    }
    Some(json!({"offsets": offsets}))
}

// Only return filesystem observations. Python owns the cutoff and all removal checks.
fn preview_mtime(input: &Value) -> Option<Value> {
    let root = Path::new(input.get("preview_mtime_root")?.as_str()?);
    if input.as_object()?.len() != 1
        || !root.is_absolute()
        || !root.parent()?.ends_with(".moru/worktrees")
        || root.canonicalize().ok()?.as_os_str() != root.as_os_str()
    {
        return None;
    }
    let meta = fs::symlink_metadata(root).ok()?;
    let mut remaining = 65_536;
    let (seconds, nanoseconds) = latest_mtime(root, &meta, 0, &mut remaining)?;
    Some(json!({"root": root, "seconds": seconds, "nanoseconds": nanoseconds}))
}

fn latest_mtime(
    directory: &Path,
    before: &fs::Metadata,
    depth: usize,
    remaining: &mut usize,
) -> Option<(i64, i64)> {
    if depth > 64 || !before.is_dir() {
        return None;
    }
    let mut latest = (before.mtime(), before.mtime_nsec());
    for entry in fs::read_dir(directory).ok()? {
        *remaining = remaining.checked_sub(1)?;
        let path = entry.ok()?.path();
        // Like os.walk(followlinks=False) + lstat, include the link itself, never its target.
        let meta = fs::symlink_metadata(&path).ok()?;
        let stamp = if meta.is_dir() {
            latest_mtime(&path, &meta, depth + 1, remaining)?
        } else {
            (meta.mtime(), meta.mtime_nsec())
        };
        latest = latest.max(stamp);
    }
    let after = fs::symlink_metadata(directory).ok()?;
    let identity = |m: &fs::Metadata| (m.dev(), m.ino(), m.mtime(), m.mtime_nsec());
    (identity(before) == identity(&after)).then_some(latest)
}

// Compare Git's existing object IDs only. The caller owns the dry-run verdict.
fn archive_matches(input: &Value) -> Option<Value> {
    let tree = input.get("archive_tree")?.as_str()?;
    let oids = input.get("oids")?.as_array()?;
    if input.as_object()?.len() != 2
        || tree.len() > 1024 * 1024
        || !(4..=2048).contains(&oids.len())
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
    // Bound membership storage by the request, even for a large checkout.
    let mut missing = HashSet::with_capacity(oids.len());
    for requested in oids {
        let oid = requested.as_str()?;
        if !valid(oid) {
            return None;
        }
        missing.insert(oid);
    }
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
        // A malformed tail must still decline after every requested ID was found.
        if !missing.is_empty() {
            missing.remove(oid);
        }
    }
    let mut matches = Vec::with_capacity(oids.len());
    for oid in oids {
        matches.push(!missing.contains(oid.as_str()?));
    }
    Some(json!({"oids": oids, "matches": matches}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn build_markers_report_original_offsets_in_request_order() {
        let first = format!("100755 {} 0\t앱\tone/build.gradle.kts\0", "a".repeat(40));
        let next = format!("100644 {} 0\tswift/Package.swift\0", "b".repeat(40));
        let mut input = json!({
            "build_index":format!("{first}{next}"),
            "markers":[["swift/Package.swift"],["missing", "앱\tone/build.gradle.kts"],
                       ["앱\tone/build.gradle.kts"],["swift/Package.swift"]]
        });
        assert_eq!(
            inspect(&input),
            Some(json!({"offsets":[first.len(),0,0,first.len()]}))
        );
        for tail in [
            next.replace("100644", "120000"),
            next.replace(&"b".repeat(40), "bad"),
            next.replace(&"b".repeat(40), &"g".repeat(64)),
            next.replace(" 0\t", " 2\t"),
            next.replace("swift/", "other/"),
            format!("{next}{next}"),
            next.trim_end_matches('\0').to_owned(),
        ] {
            input["build_index"] = json!(format!("{first}{tail}"));
            assert!(inspect(&input).is_none());
        }
    }

    #[test]
    fn preview_uses_link_metadata_and_includes_root_and_nested_entries() {
        use std::{
            os::unix::fs::symlink,
            time::{Duration, UNIX_EPOCH},
        };
        let base = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("moru-aux-preview-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let root = base.join(".moru/worktrees/old");
        let nested = root.join("src");
        fs::create_dir_all(&nested).unwrap();
        let leaf = fs::File::create(nested.join("file")).unwrap();
        symlink(&root, nested.join("loop")).unwrap();
        let alias = root.with_file_name("alias");
        symlink(&root, &alias).unwrap();
        let input = json!({"preview_mtime_root":root});
        assert!(inspect(&json!({"preview_mtime_root":alias})).is_none());
        assert!(inspect(&json!({"preview_mtime_root":nested})).is_none());
        let meta = fs::symlink_metadata(&root).unwrap();
        assert!(latest_mtime(&root, &meta, 0, &mut 1).is_none());
        assert!(latest_mtime(&root, &meta, 64, &mut 10).is_none());
        let future = std::time::SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs()
            + 3600;
        let stamp =
            |seconds| fs::FileTimes::new().set_modified(UNIX_EPOCH + Duration::from_secs(seconds));
        leaf.set_times(stamp(future)).unwrap();
        assert_eq!(inspect(&input).unwrap()["seconds"], future);
        fs::File::open(&root)
            .unwrap()
            .set_times(stamp(future + 1))
            .unwrap();
        assert_eq!(inspect(&input).unwrap()["seconds"], future + 1);
        fs::remove_dir_all(base).unwrap();
    }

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
    fn preview_validates_all_tree_rows_even_after_matching_the_full_batch() {
        use std::fmt::Write;
        for width in [40, 64] {
            let mut tree = String::new();
            for index in 0..4096 {
                write!(tree, "100644 blob {index:0width$x}\tfile-{index}\0").unwrap();
            }
            let oids: Vec<_> = (0..2048).map(|i| format!("{i:0width$x}")).collect();
            let mut request = json!({"archive_tree": tree, "oids": oids});
            let reply = inspect(&request).unwrap();
            assert_eq!(reply["oids"], request["oids"]);
            assert_eq!(reply["matches"], json!(vec![true; 2048]));
            let other = "d".repeat(if width == 40 { 64 } else { 40 });
            for tail in [
                format!("100644 blob {other}\twrong-width\0"),
                format!("100644 blob {}\t\0", oids[0]),
                format!("040000 tree {}\tunexpected\0", oids[1]),
                "broken\0".to_string(),
            ] {
                request["archive_tree"] = json!(format!("{tree}{tail}"));
                assert!(inspect(&request).is_none());
            }
        }
    }

    #[test]
    fn preview_keeps_absent_duplicates_and_recognizes_late_links_and_commits() {
        let absent = "f".repeat(40);
        let link = "c".repeat(40);
        let commit = "b".repeat(40);
        let mut request = json!({"archive_tree": "", "oids": [absent, link, absent, commit, link]});
        assert_eq!(inspect(&request).unwrap()["matches"], json!(vec![false; 5]));
        let first = format!("120000 blob {link}\tlink\0");
        request["archive_tree"] = json!(format!("{first}160000 commit {commit}\tsubmodule\0"));
        let reply = inspect(&request).unwrap();
        assert_eq!(reply["oids"], request["oids"]);
        assert_eq!(reply["matches"], json!([false, true, false, true, true]));
    }

    #[test]
    fn preview_declines_malformed_tree_and_mixed_object_formats() {
        let oid = "a".repeat(40);
        let mut request = json!({"archive_tree": "missing terminator", "oids": vec![&oid; 4]});
        assert!(inspect(&request).is_none());
        request["archive_tree"] = json!(format!("100644 blob {oid}\tfile\0"));
        request["oids"][1] = json!("b".repeat(64));
        assert!(inspect(&request).is_none());
        for count in [3, 2049] {
            request["oids"] = json!(vec![&oid; count]);
            assert!(inspect(&request).is_none());
        }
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
