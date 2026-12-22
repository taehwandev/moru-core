//! owner: MemorySource; allowed imports: std/JSON/read-only filesystem/process/profile owners;
//! forbidden imports: memory writes, Git mutations, providers, lifecycle authority;
//! callers/tests: memory blob probe; verification: worktree/index/filter/path oracles.
use crate::{
    discovery_fs::DiscoveryFs, memory_files::MemoryFiles, memory_json::MemoryJson,
    memory_terms::MemoryTerms, python_encoding::PythonEncoding, python_text::PythonText,
    read_process::capture_raw,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};

pub(crate) struct MemorySource;
impl MemorySource {
    pub(crate) fn evaluate(payload: &Value) -> Option<Value> {
        let content = payload.get("content");
        if payload.as_object()?.len() != 6 + usize::from(content.is_some())
            || payload.get("unicode")?.as_str()? != MemoryTerms::version()
            || payload.get("stdin_eof")?.as_bool()? != true
            || payload.get("encoding")?.as_str()? != "utf-8"
            || !PythonEncoding::utf8()
        {
            return None;
        }
        let root = Path::new(payload.get("root")?.as_str()?);
        let tracked = payload.get("tracked")?.as_bool()?;
        if !root.is_absolute() || MemoryFiles::descriptor(root)? {
            return None;
        }
        if let Some(paths) = payload.get("paths") {
            if !tracked {
                return None;
            }
            return Self::capture_batch(paths, content, |path| Self::blob(root, path, true));
        }
        if content.is_some() {
            return None;
        }
        Self::blob(root, payload.get("path")?.as_str()?, tracked)
    }

    // Each tracked path needs two Git reads, each with a two-second timeout.
    // Two paths fit the existing ten-second transport without speculative reads.
    fn capture_batch(
        paths: &Value,
        content: Option<&Value>,
        mut read: impl FnMut(&str) -> Option<Value>,
    ) -> Option<Value> {
        let paths = match paths.as_array()?.as_slice() {
            [only] if content.is_some() => vec![only.as_str()?],
            [first, second] if first != second => vec![first.as_str()?, second.as_str()?],
            _ => return None,
        };
        if let Some(record) = content {
            Self::check_content(record, &paths)?;
        }
        let mut sources = Vec::new();
        for path in paths {
            let Some(result) = read(path) else {
                return Some(json!({"sources":sources,"declined":true}));
            };
            if result.get("decode_error").is_some() {
                return Some(result);
            }
            let blob = result.get("blob")?.as_str()?;
            if blob.is_empty() {
                return Some(json!({"invalid":true}));
            }
            sources.push(json!({"path":path,"blob":blob}));
        }
        let mut result = json!({"sources": sources});
        if let Some(mut record) = content.cloned() {
            record["source_files"].as_array_mut()?.extend(sources);
            if let Some(digest) = MemoryJson::digest(&record) {
                result["digest"] = json!(digest);
            }
        }
        Some(result)
    }

    // Only normalized capture fields and the completed first pair are input
    // to the final digest. No path in that prefix is read a second time.
    fn check_content(record: &Value, paths: &[&str]) -> Option<()> {
        let fields = record.as_object()?;
        let mut expected = 5;
        for key in ["body", "source", "scope", "review_on"] {
            fields.get(key)?.as_str()?;
        }
        for key in ["applies_when", "not_when"] {
            if let Some(value) = fields.get(key) {
                value.as_str()?;
                expected += 1;
            }
        }
        let prefix = fields.get("source_files")?.as_array()?;
        if fields.len() != expected || !matches!(prefix.len(), 0 | 2) {
            return None;
        }
        for (index, file) in prefix.iter().enumerate() {
            let path = file.get("path")?.as_str()?;
            if file.as_object()?.len() != 2
                || !Self::valid_path(path)
                || !Self::valid_blob(file.get("blob")?.as_str()?)
                || paths.contains(&path)
                || (index == 1 && prefix[0]["path"] == path)
            {
                return None;
            }
        }
        Some(())
    }
    fn blob(root: &Path, path: &str, tracked: bool) -> Option<Value> {
        if !Self::valid_path(path) {
            return Some(json!({"blob":""}));
        }
        // The caller already resolved this root in its original process.
        // Unknown/direct protocol roots retain the Python owner.
        if DiscoveryFs::resolve(root)?.as_path() != root {
            return None;
        }
        let candidate = root.join(path);
        let resolved = match DiscoveryFs::resolve(&candidate) {
            Some(resolved) => resolved,
            None => {
                return match fs::symlink_metadata(&candidate) {
                    Err(error)
                        if matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) =>
                    {
                        Some(json!({"blob":""}))
                    }
                    _ => None, // Preserve Python's loop/uncertain-resolution errors.
                };
            }
        };
        // Match strict resolve equality: reject both final and ancestor links.
        if resolved != candidate || !fs::metadata(&candidate).is_ok_and(|m| m.is_file()) {
            return Some(json!({"blob":""}));
        }
        if tracked {
            let checked = capture_raw(
                Command::new("git")
                    .stdin(Stdio::null())
                    .arg("--literal-pathspecs")
                    .arg("-C")
                    .arg(root)
                    .args(["ls-files", "--error-unmatch", "--", path]),
                Duration::from_secs(2),
            )
            .ok()?;
            if !checked.is_some_and(|(_, _, success)| success) {
                return Some(json!({"blob":""}));
            }
        }
        let result = capture_raw(
            Command::new("git")
                .stdin(Stdio::null())
                .arg("-C")
                .arg(root)
                .args(["hash-object", "--no-filters", "--", path]),
            Duration::from_secs(2),
        )
        .ok()?;
        let Some((stdout, stderr, success)) = result else {
            return Some(json!({"blob":""}));
        };
        // Python decodes stdout before stderr even on nonzero exits. Return
        // the failing bytes so the bridge raises the same error without replay.
        for bytes in [&stdout, &stderr] {
            if std::str::from_utf8(bytes).is_err() {
                return Some(json!({"decode_error":bytes}));
            }
        }
        let text = std::str::from_utf8(&stdout).ok()?;
        let blob = text.trim_matches(PythonText::whitespace);
        Some(json!({"blob":if success && Self::valid_blob(blob) {
            blob
        } else {
            ""
        }}))
    }
    fn valid_path(path: &str) -> bool {
        (1..=300).contains(&path.chars().count())
            && path.chars().all(PythonText::printable)
            && !path.contains('\\')
            && path
                .split('/')
                .all(|p| !p.is_empty() && ![".", "..", ".git"].contains(&p))
    }
    fn valid_blob(blob: &str) -> bool {
        matches!(blob.len(), 40 | 64)
            && blob
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tracked_capture_orders_blobs_and_preserves_the_read_prefix() {
        let paths = json!(["한 글", "b"]);
        let first = json!({"path":"한 글","blob":"a".repeat(40)});
        let second = json!({"path":"b","blob":"b".repeat(64)});
        for (last, expected) in [
            (
                Some(json!({"blob":second["blob"]})),
                json!({"sources":[first,second]}),
            ),
            (None, json!({"sources":[first],"declined":true})),
            (Some(json!({"blob":""})), json!({"invalid":true})),
            (
                Some(json!({"decode_error":[255]})),
                json!({"decode_error":[255]}),
            ),
        ] {
            let mut seen = Vec::new();
            let result = MemorySource::capture_batch(&paths, None, |path| {
                seen.push(path.to_owned());
                if path == "b" {
                    last.clone()
                } else {
                    Some(json!({"blob":first["blob"]}))
                }
            });
            assert_eq!(result, Some(expected));
            assert_eq!(seen, ["한 글", "b"]);
        }
    }

    #[test]
    fn tracked_capture_rejects_bad_pairs_and_stops_on_the_first_failure() {
        for paths in [
            json!([]),
            json!(["a"]),
            json!(["a", "b", "c"]),
            json!(["a", "a"]),
            json!(["a", 1]),
        ] {
            assert!(
                MemorySource::capture_batch(&paths, None, |_| panic!("unexpected read")).is_none()
            );
        }
        let result = MemorySource::capture_batch(&json!(["a", "b"]), None, |path| {
            assert_eq!(path, "a");
            Some(json!({"blob":""}))
        });
        assert_eq!(result, Some(json!({"invalid":true})));
    }

    #[test]
    fn final_capture_includes_prior_blobs_and_rejects_open_content_before_reads() {
        let mut content = json!({"body":"한글","source":"note","scope":"task","review_on":"2099-01-01",
            "applies_when":"ready","source_files":[{"path":"a","blob":"a".repeat(40)},{"path":"b","blob":"b".repeat(64)}]});
        let result = MemorySource::capture_batch(&json!(["한"]), Some(&content), |path| {
            assert_eq!(path, "한");
            Some(json!({"blob":"c".repeat(40)}))
        })
        .unwrap();
        assert_eq!(
            result["digest"],
            "80ca05a1c3537fc41ab3792d99925a243a6aac25c666a790c70737e0acf06720"
        );
        assert_eq!(
            result["sources"],
            json!([{"path":"한","blob":"c".repeat(40)}])
        );
        assert_eq!(content["source_files"].as_array().unwrap().len(), 2);
        let refuse = |_: &str| -> Option<Value> { panic!("read before content admission") };
        assert!(MemorySource::capture_batch(&json!(["a"]), Some(&content), refuse).is_none());
        content["analysis"] = json!({});
        assert!(MemorySource::capture_batch(&json!(["한"]), Some(&content), refuse).is_none());
    }
}
