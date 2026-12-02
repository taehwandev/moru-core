//! Owner: Android snapshot/manifest comparison and bounded Git identity reads.
//! Allowed: std filesystem/process/thread primitives. Forbidden: network,
//! snapshot installation, writes, Python execution or lifecycle authority.
//! Callers/tests: native manifest ingress; unit vectors and process parity tests.
use std::{collections::BTreeSet, fs, io::{self, Read, Write}, path::Path,
    process::{Command, Stdio}, sync::mpsc, thread, time::{Duration, Instant}};

const MANIFEST: &str = "platforms/android/skills/android-external-skill-source-coverage/references/current-guidance.md";
const SOURCES: &[(&str, &str)] = &[
    ("android", "/private/tmp/notmid-moru-source-android-skills"),
    ("compose", "/private/tmp/notmid-moru-source-compose-performance-skills"),
    ("chrisbanes", "/private/tmp/notmid-moru-source-chrisbanes-skills"),
];

pub(crate) struct AndroidManifest;

type Report = (i32, Vec<u8>, String);

impl AndroidManifest {
    pub(crate) fn evaluate(root: &Path) -> io::Result<Report> {
        let sources: Vec<_> = SOURCES.iter().map(|(name, path)| (*name, Path::new(path))).collect();
        Self::evaluate_with_sources(root, &sources)
    }

    fn evaluate_with_sources(root: &Path, sources: &[(&str, &Path)]) -> io::Result<Report> {
        let manifest = root.join(MANIFEST);
        if snapshot_metadata(&manifest)?.is_none() {
            return Ok((1, Vec::new(), format!("missing manifest: {}\n", manifest.display())));
        }
        let text = fs::read_to_string(manifest)?.replace("\r\n", "\n").replace('\r', "\n");
        let mut out = Vec::new();
        let mut err = String::new();
        let mut failed = false;
        for (name, source) in sources {
            if snapshot_metadata(source)?.is_none() {
                err.push_str(&format!("[{name}] missing source snapshot: {}\n", source.display()));
                failed = true;
                continue;
            }
            let mut actual = BTreeSet::new();
            walk(source, source, &mut actual)?;
            let listed = listed(&text, source)?;
            let mut missing: Vec<_> = actual.difference(&listed).collect();
            if missing.iter().any(|path| std::str::from_utf8(path).is_err()) {
                missing.sort_by_cached_key(|path| surrogateescape_order(path));
            }
            let stale: Vec<_> = listed.difference(&actual).collect();
            let head = head(source)?;
            writeln!(out, "[{name}] commit={head} actual={} listed={} missing={} stale={}",
                actual.len(), listed.len(), missing.len(), stale.len())?;
            for (label, paths) in [("missing", missing), ("stale", stale)] {
                if !paths.is_empty() {
                    failed = true;
                    writeln!(out, "{label}:")?;
                    for path in paths {
                        out.extend_from_slice(b"- ");
                        out.extend_from_slice(path);
                        out.push(b'\n');
                    }
                }
            }
        }
        Ok((i32::from(failed), out, err))
    }
}

fn walk(root: &Path, directory: &Path, files: &mut BTreeSet<Vec<u8>>) -> io::Result<()> {
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(error) if matches!(error.kind(), io::ErrorKind::PermissionDenied | io::ErrorKind::NotADirectory) => return Ok(()),
        Err(error) => return Err(error),
    };
    for entry in entries {
        let entry = entry?;
        let path = entry.path();
        if snapshot_file(&path)? {
            let relative = path.strip_prefix(root).map_err(io::Error::other)?;
            if relevant(&relative.to_string_lossy()) {
                files.insert(relative.as_os_str().as_encoded_bytes().to_vec());
            }
        }
        // pathlib rglob does not descend through directory symlinks.
        if entry.file_type()?.is_dir() { walk(root, &path, files)?; }
    }
    Ok(())
}

fn relevant(path: &str) -> bool {
    matches!(path.rsplit('/').next().unwrap_or(""), "SKILL.md" | "README.md" | "INDEX.md" |
        "CONTRIBUTING.md" | "AGENTS.md" | "CLAUDE.md" | "skills.schema.json")
        || path.contains("/references/") || path.starts_with("docs/")
}

fn surrogateescape_order(path: &[u8]) -> Vec<u32> {
    // Python compares decoded code points. Invalid UTF-8 bytes sort as
    // U+DC80..U+DCFF, before supplementary characters such as emoji.
    let mut key = Vec::with_capacity(path.len());
    for chunk in path.utf8_chunks() {
        key.extend(chunk.valid().chars().map(u32::from));
        key.extend(chunk.invalid().iter().map(|byte| 0xdc00 + u32::from(*byte)));
    }
    key
}

fn snapshot_file(path: &Path) -> io::Result<bool> {
    Ok(snapshot_metadata(path)?.is_some_and(|metadata| metadata.is_file()))
}

fn snapshot_metadata(path: &Path) -> io::Result<Option<fs::Metadata>> {
    match fs::metadata(path) {
        Ok(metadata) => Ok(Some(metadata)),
        Err(error)
            if matches!(error.kind(), io::ErrorKind::NotFound | io::ErrorKind::NotADirectory)
                || error.raw_os_error() == Some(libc::ELOOP) =>
        {
            Ok(None)
        }
        // pathlib handles other stat errors differently across Python versions.
        Err(error) => Err(error),
    }
}

fn doc_candidates(text: &str) -> impl Iterator<Item = &str> {
    let mut tail = text;
    std::iter::from_fn(move || {
        loop {
            let (_, after_open) = tail.split_once('`')?;
            let (candidate, after_close) = after_open.split_once('`')?;
            // An empty match leaves the second tick as a possible opener.
            tail = if candidate.is_empty() { after_open } else { after_close };
            if !candidate.starts_with('/') && (candidate.ends_with(".md") || candidate.ends_with(".json")) {
                return Some(candidate);
            }
        }
    })
}

fn listed(text: &str, root: &Path) -> io::Result<BTreeSet<Vec<u8>>> {
    let mut result = BTreeSet::new();
    for candidate in doc_candidates(text) {
        if !candidate.contains('\0') && snapshot_file(&root.join(candidate))? {
            result.insert(candidate.as_bytes().to_vec());
        }
    }
    Ok(result)
}

fn head(root: &Path) -> io::Result<String> {
    let mut child = Command::new("git").arg("-C").arg(root).args(["rev-parse", "HEAD"])
        .stdout(Stdio::piped()).stderr(Stdio::null()).spawn()?;
    let mut pipe = child.stdout.take().ok_or_else(|| io::Error::other("missing Git stdout"))?;
    let (sender, receiver) = mpsc::channel();
    thread::spawn(move || {
        let mut bytes = Vec::new();
        let result = pipe.read_to_end(&mut bytes).map(|_| bytes);
        let _ = sender.send(result);
    });
    let deadline = Instant::now() + Duration::from_secs(10);
    let status = loop {
        match child.try_wait()? {
            Some(status) => break status,
            None if Instant::now() < deadline => thread::sleep(Duration::from_millis(2)),
            None => { let _ = child.kill(); let _ = child.wait(); return Ok("unknown".into()); }
        }
    };
    let Ok(bytes) = receiver.recv_timeout(deadline.saturating_duration_since(Instant::now())) else {
        return Ok("unknown".into());
    };
    // subprocess text decoding happens even for a failed Git process.
    let text = String::from_utf8(bytes?).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    Ok(if status.success() {
        text.replace("\r\n", "\n").replace('\r', "\n")
            .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)).to_owned()
    } else { "unknown".into() })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{path::PathBuf, sync::atomic::{AtomicUsize, Ordering}};
    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let path = std::env::temp_dir().join(format!("moru-android-manifest-{}-{}",
                std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
        fn write(&self, path: &str, text: &str) {
            let path = self.0.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, text).unwrap();
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
    }
    #[test]
    fn backticks_preserve_noncanonical_names_and_match_nonempty_spans() {
        let fixture = Fixture::new();
        fixture.write("README.md", "");
        fixture.write("line\nbreak.md", "");
        fixture.write("directory/child.json", "");
        let text = "``README.md` `./README.md` `directory//child.json` `line\nbreak.md` `absent.md` `/README.md`";
        let actual = listed(text, &fixture.0).unwrap();
        assert_eq!(actual, ["README.md", "./README.md", "directory//child.json", "line\nbreak.md"]
            .into_iter().map(|path| path.as_bytes().to_vec()).collect());
    }
    #[test]
    fn source_order_sorted_differences_and_unknown_git_are_preserved() {
        let fixture = Fixture::new();
        fixture.write(MANIFEST, "`README.md` `notes.md` `./README.md`\r\n");
        for path in ["snapshot/README.md", "snapshot/notes.md", "snapshot/docs/z.png", "snapshot/docs/a.md"] {
            fixture.write(path, "");
        }
        let source = fixture.0.join("snapshot");
        let absent = fixture.0.join("absent");
        let (code, out, err) = AndroidManifest::evaluate_with_sources(&fixture.0,
            &[("missing-first", &absent), ("second", &source)]).unwrap();
        assert_eq!(code, 1);
        assert_eq!(out.as_slice(), b"[second] commit=unknown actual=3 listed=3 missing=2 stale=2\nmissing:\n- docs/a.md\n- docs/z.png\nstale:\n- ./README.md\n- notes.md\n");
        assert_eq!(err, format!("[missing-first] missing source snapshot: {}\n", absent.display()));
        fixture.write(MANIFEST, "`README.md` `docs/a.md` `docs/z.png`");
        // Binary docs are relevant but cannot be listed by the .md/.json filter.
        assert_eq!(AndroidManifest::evaluate_with_sources(&fixture.0, &[("second", &source)]).unwrap().0, 1);
        fs::remove_file(source.join("docs/z.png")).unwrap();
        assert_eq!(AndroidManifest::evaluate_with_sources(&fixture.0, &[("second", &source)]).unwrap().0, 0);
    }
    #[cfg(unix)]
    #[test]
    fn file_symlinks_are_included_but_directory_symlinks_are_not_walked() {
        use std::os::unix::fs::symlink;
        let fixture = Fixture::new();
        fixture.write("source/README.md", "");
        fixture.write("outside/INDEX.md", "");
        let source = fixture.0.join("source");
        symlink("../outside", source.join("docs")).unwrap();
        symlink("../outside/INDEX.md", source.join("SKILL.md")).unwrap();
        symlink("absent", source.join("CLAUDE.md")).unwrap();
        let mut actual = BTreeSet::new();
        walk(&source, &source, &mut actual).unwrap();
        assert_eq!(actual, ["README.md", "SKILL.md"].into_iter()
            .map(|path| path.as_bytes().to_vec()).collect());
        assert!(listed("`docs/INDEX.md`", &source).unwrap().contains(b"docs/INDEX.md".as_slice()));
    }
    #[test]
    fn candidate_filter_preserves_delimiters_and_spelling() {
        let cases: &[(&str, &[&str])] = &[
            ("``foo.md`", &["foo.md"]),
            ("`a.md``b.json`", &["a.md", "b.json"]),
            ("```a.md```", &["a.md"]),
            ("````", &[]),
            ("`a.md` then `unclosed.json", &["a.md"]),
            ("`/a.md` `a.md.bak` `dir/\nsub.md`", &["dir/\nsub.md"]),
            ("`./문서/설명.md` `a/../café.json`", &["./문서/설명.md", "a/../café.json"]),
        ];
        for (text, expected) in cases {
            assert_eq!(doc_candidates(text).collect::<Vec<_>>().as_slice(), *expected, "{text:?}");
        }
    }

    #[test]
    fn listed_paths_with_nul_are_ignored() {
        let fixture = Fixture::new();
        fixture.write("README.md", "");
        let paths = listed("`README.md` `invalid\0name.md`", &fixture.0).unwrap();
        assert_eq!(paths, BTreeSet::from([b"README.md".to_vec()]));
    }

    #[test]
    fn surrogateescape_sort_preserves_python_codepoint_order() {
        let mut paths: Vec<&[u8]> = vec![
            "docs/😀.md".as_bytes(),
            b"docs/\xff.md",
            "docs/é.md".as_bytes(),
            b"docs/\xf0\x9f.md",
        ];
        paths.sort_by_cached_key(|path| surrogateescape_order(path));
        assert_eq!(
            paths,
            [
                "docs/é.md".as_bytes(),
                b"docs/\xf0\x9f.md",
                b"docs/\xff.md",
                "docs/😀.md".as_bytes(),
            ]
        );
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn non_utf8_names_are_reported_as_bytes_only_when_relevant() {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};

        let fixture = Fixture::new();
        fixture.write(MANIFEST, "`README.md`");
        fixture.write("snapshot/README.md", "");
        fixture.write("snapshot/docs/😀.md", "");
        let source = fixture.0.join("snapshot");
        for path in [b"image-\xff.png".as_slice(), b"docs/\xff.md".as_slice()] {
            fs::write(source.join(OsStr::from_bytes(path)), "").unwrap();
        }
        let (code, output, error) =
            AndroidManifest::evaluate_with_sources(&fixture.0, &[("source", &source)]).unwrap();
        assert_eq!(code, 1);
        assert!(error.is_empty());
        let mut expected =
            b"[source] commit=unknown actual=3 listed=1 missing=2 stale=0\nmissing:\n- docs/\xff.md\n".to_vec();
        expected.extend_from_slice("- docs/😀.md\n".as_bytes());
        assert_eq!(output, expected);
    }

    #[cfg(unix)]
    #[test]
    fn path_probe_distinguishes_missing_files_from_indeterminate_errors() {
        use std::os::unix::fs::symlink;
        let fixture = Fixture::new();
        fixture.write("README.md", "");
        symlink("loop.md", fixture.0.join("loop.md")).unwrap();
        for name in ["absent.md", "loop.md", "README.md/child.md"] {
            assert!(!snapshot_file(&fixture.0.join(name)).unwrap(), "{name}");
        }
        let invalid = format!("`{}.md`", "a".repeat(4096));
        assert_eq!(
            listed(&invalid, &fixture.0).unwrap_err().raw_os_error(),
            Some(libc::ENAMETOOLONG),
        );
    }
    #[test]
    fn coverage_preserves_root_reference_exclusion_and_nested_rules() {
        for path in ["SKILL.md", "x/README.md", "x/references/code.kt", "docs/image.png", "x/skills.schema.json"] {
            assert!(relevant(path), "{path}");
        }
        for path in ["references/code.kt", "readme.md", "x/docs/code.kt", "code.kt"] {
            assert!(!relevant(path), "{path}");
        }
    }

    #[cfg(unix)]
    mod local_profiles {
        include!("android_manifest_profile_tests.rs");
    }
    #[test]
    fn missing_manifest_keeps_diagnostic_and_exit() {
        let root = Path::new("/nonexistent-moru-manifest-unit-fixture");
        let (code, out, err) = AndroidManifest::evaluate(root).unwrap();
        assert_eq!(code, 1);
        assert!(out.is_empty());
        assert_eq!(err, format!("missing manifest: {}\n", root.join(MANIFEST).display()));
    }

    #[cfg(unix)]
    #[test]
    fn inaccessible_by_shape_roots_emit_missing_diagnostics_without_git() {
        use std::os::unix::fs::symlink;
        let fixture = Fixture::new();
        fixture.write("obstacle", "");
        let obstacle = fixture.0.join("obstacle");
        let (code, out, err) = AndroidManifest::evaluate_with_sources(&obstacle, &[]).unwrap();
        assert_eq!(code, 1);
        assert!(out.is_empty());
        assert_eq!(err, format!("missing manifest: {}\n", obstacle.join(MANIFEST).display()));

        fixture.write(MANIFEST, "");
        let looped = fixture.0.join("looped");
        symlink("looped", &looped).unwrap();
        let sources = [("looped", looped.as_path())];
        let (code, out, err) = AndroidManifest::evaluate_with_sources(&fixture.0, &sources).unwrap();
        assert_eq!(code, 1);
        assert!(out.is_empty());
        assert_eq!(err, format!("[looped] missing source snapshot: {}\n", looped.display()));
    }
}
