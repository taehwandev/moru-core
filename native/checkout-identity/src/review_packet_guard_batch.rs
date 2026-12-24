//! owner: review packet index and ignore checks for locally validated sources;
//! allowed imports: parent path validation, bounded Git reader and std collections/path;
//! forbidden imports: file contents, Git mutations, process execution and providers;
//! callers/tests: ReviewPacketGuardLoad and the batch fixtures below;
//! verification: complete stage-zero set, ignored paths and ordered individual fallback.
use super::ReviewPacketGuardLoad as Guard;
use std::{collections::BTreeSet, path::Path};

type GitReply = Option<(Vec<u8>, i32)>;

pub(super) fn check(
    root: &Path,
    targets: &[(&str, &str)],
    mut git: impl FnMut(&[&str], bool, u64) -> GitReply,
) -> Result<(), String> {
    if all_regular(root, targets, &mut git) {
        return Ok(());
    }
    // Discard incomplete evidence. Recheck in request order, including the
    // local checks, to preserve the original first error and deleted paths.
    for &(label, rel) in targets {
        let local = Guard::local_path(root, label, rel)?;
        let (_, ign_rc) = git(
            &["check-ignore", "-q", "--no-index", "--", rel],
            false,
            4096,
        )
        .ok_or_else(|| "git could not run in the project directory or timed out".to_owned())?;
        if ign_rc == 0 {
            return Err(format!("{label}: path is ignored by Git"));
        }
        if ign_rc != 1 {
            return Err("git check-ignore failed; project must be a readable Git work tree".into());
        }
        let (st_out, st_rc) = git(&["ls-files", "--stage", "-z", "--", rel], true, 64 * 1024)
            .ok_or_else(|| "git could not run in the project directory or timed out".to_owned())?;
        if st_rc != 0 {
            return Err("git ls-files failed; project must be a readable Git work tree".into());
        }
        let mut modes = Guard::extract_modes(&st_out, rel);
        if modes.is_empty() && local.is_none() {
            let (tr_out, tr_rc) = git(&["ls-tree", "-z", "HEAD", "--", rel], true, 64 * 1024)
                .ok_or_else(|| {
                    "git could not run in the project directory or timed out".to_owned()
                })?;
            if tr_rc != 0 {
                return Err("git ls-tree failed; project must be a readable Git work tree".into());
            }
            modes = Guard::extract_modes(&tr_out, rel);
        }
        if modes.is_empty() || modes.iter().any(|m| m != "100644" && m != "100755") {
            return Err(format!("{label}: path is not a Git-tracked regular file"));
        }
    }
    Ok(())
}

fn all_regular(
    root: &Path,
    targets: &[(&str, &str)],
    git: &mut impl FnMut(&[&str], bool, u64) -> GitReply,
) -> bool {
    if !(2..=64).contains(&targets.len()) {
        return false;
    }
    let mut expected = BTreeSet::new();
    let mut ignore = vec!["check-ignore", "--no-index", "--"];
    let mut index = vec!["ls-files", "--stage", "-z", "--"];
    for &(label, rel) in targets {
        // check-ignore cannot take --literal-pathspecs. Only admit plain
        // spellings. The local check caps each path at 300 characters.
        if !rel
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-/".contains(&b))
            || !expected.insert(rel)
            || !matches!(Guard::local_path(root, label, rel), Ok(Some(path)) if path == root.join(rel))
        {
            return false;
        }
        ignore.push(rel);
        index.push(rel);
    }
    if !matches!(git(&ignore, false, 4096), Some((out, 1)) if out.is_empty()) {
        return false;
    }
    let Some((records, 0)) = git(&index, true, 64 * 1024) else {
        return false;
    };
    exact_index(&records, expected)
}

fn exact_index(records: &[u8], mut expected: BTreeSet<&str>) -> bool {
    let Some(rows) = std::str::from_utf8(records)
        .ok()
        .and_then(|s| s.strip_suffix('\0'))
    else {
        return false;
    };
    let mut width = None;
    for row in rows.split('\0') {
        let Some((meta, path)) = row.split_once('\t') else {
            return false;
        };
        let Some((mode, rest)) = meta.split_once(' ') else {
            return false;
        };
        let Some(oid) = rest.strip_suffix(" 0") else {
            return false;
        };
        if !matches!(mode, "100644" | "100755")
            || !matches!(oid.len(), 40 | 64)
            || width.is_some_and(|n| n != oid.len())
            || !oid.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
            || oid.bytes().all(|b| b == b'0')
            || !expected.remove(path)
        {
            return false;
        }
        width = Some(oid.len());
    }
    expected.is_empty()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn sixteen_regular_paths_take_two_git_calls() {
        let root = std::env::temp_dir().join(format!("moru-batch-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        let names: Vec<_> = (0..16).map(|i| format!("file-{i}.rs")).collect();
        for name in &names {
            fs::write(root.join(name), b"").unwrap();
        }
        let paths: Vec<_> = names.iter().map(String::as_str).collect();
        let targets: Vec<_> = paths.iter().map(|&name| ("source", name)).collect();
        for size in [40, 64] {
            let mut calls = 0;
            let output: String = paths
                .iter()
                .rev()
                .map(|p| format!("100755 {} 0\t{p}\0", "a".repeat(size)))
                .collect();
            check(&root, &targets, |args, literal, limit| {
                calls += 1;
                match calls {
                    1 => {
                        assert_eq!(&args[..3], &["check-ignore", "--no-index", "--"]);
                        assert_eq!(&args[3..], paths.as_slice());
                        assert!(!literal);
                        Some((vec![], 1))
                    }
                    2 => {
                        assert_eq!(&args[..4], &["ls-files", "--stage", "-z", "--"]);
                        assert_eq!(&args[4..], paths.as_slice());
                        assert!(literal);
                        assert_eq!(limit, 64 * 1024);
                        Some((output.as_bytes().to_vec(), 0))
                    }
                    _ => panic!("unexpected fallback"),
                }
            })
            .unwrap();
            assert_eq!(calls, 2);
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn ambiguous_or_failed_batches_restart_at_the_first_label() {
        let root = std::env::temp_dir().join(format!("moru-fallback-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        fs::write(root.join("first"), b"").unwrap();
        fs::write(root.join("second"), b"").unwrap();
        fs::write(root.join(".env"), b"").unwrap();
        fs::write(root.join("*.rs"), b"").unwrap();
        std::os::unix::fs::symlink("second", root.join("link")).unwrap();
        for blocked in [".env", "link"] {
            let targets = [("private", blocked), ("normal", "first")];
            let error = check(&root, &targets, |_, _, _| panic!()).unwrap_err();
            assert!(error.starts_with("private: "));
        }
        for (second, ignore, index) in [
            ("second", None, None),
            ("second", Some((vec![], 128)), None),
            ("second", Some((b"first\n".to_vec(), 0)), None),
            ("second", Some((b"first\n".to_vec(), 1)), None),
            ("second", Some((vec![], 1)), Some((vec![], 128))),
            ("second", Some((vec![], 1)), Some((vec![], 0))),
            ("second", Some((vec![], 1)), None),
            ("first", None, None),
            ("missing", None, None),
            (".env", None, None),
            ("link", None, None),
            ("*.rs", None, None),
        ] {
            let mut calls = 0;
            let result = check(&root, &[("a", "first"), ("b", second)], |args, _, _| {
                calls += 1;
                match args {
                    ["check-ignore", "--no-index", "--", "first", "second"] => ignore.clone(),
                    ["ls-files", "--stage", "-z", "--", "first", "second"] => index.clone(),
                    ["check-ignore", "-q", "--no-index", "--", "first"] => Some((vec![], 0)),
                    _ => panic!("unexpected Git arguments"),
                }
            });
            assert_eq!(result.unwrap_err(), "a: path is ignored by Git");
            if second != "second" {
                assert_eq!(calls, 1);
            }
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn index_requires_every_requested_literal_regular_entry_once() {
        let oid = "a".repeat(40);
        let valid = format!("100644 {oid} 0\ta\x00100755 {oid} 0\tb\0");
        let matches = |rows: &str| exact_index(rows.as_bytes(), BTreeSet::from(["a", "b"]));
        assert!(matches(&valid));
        for invalid in [
            valid.replace("100755", "120000"),
            valid.replace("100644", "160000"),
            valid.replace(" 0\t", " 1\t"),
            valid.replace(&oid, "abc"),
            valid.replace(&oid, &"g".repeat(40)),
            valid.replace(&oid, &"0".repeat(40)),
            valid.replacen(&oid, &"a".repeat(64), 1),
            valid.replace("\tb", "\ta"),
            valid.replace("\tb", "\tB"),
            valid.trim_end_matches('\0').to_owned(),
            format!("{valid}{valid}"),
            format!("100644 {oid} 0\ta\0"),
        ] {
            assert!(!matches(&invalid));
        }
    }
}
