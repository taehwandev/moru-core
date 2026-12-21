//! owner: OverheadCollection; allowed imports: guarded reader, session/timing tallies, aggregate projection, clock, std/JSON;
//! forbidden imports: writes, providers, shell execution; callers/tests: report construction;
//! verification: glob order, hidden/excluded files, subagents and pre-filter shared counters.
use crate::{
    overhead_aggregate::OverheadAggregate, overhead_cli::OverheadCli,
    overhead_clock::OverheadClock, overhead_process::OverheadProcess,
    overhead_session::OverheadSession, overhead_timings::OverheadTimings,
};
use serde_json::{json, Value};
#[path = "overhead_glob.rs"]
mod glob;
use glob::OverheadGlob;
use std::{
    fs,
    io::{BufRead, BufReader},
    os::unix::ffi::OsStrExt,
    path::{Path, PathBuf},
};

pub(crate) struct OverheadCollection {
    pub(crate) sessions: Vec<crate::python_json::Value>,
    pub(crate) shared: Value,
}
impl OverheadCollection {
    pub(crate) fn read(
        args: &OverheadCli,
        roots: &[String],
        clock: &OverheadClock,
    ) -> Option<Self> {
        let mut projects = Vec::new();
        for base in OverheadGlob::directories(&args.projects_dir)? {
            Self::entries(&base, Some(&mut projects), None)?;
        }
        let mut files = Vec::new();
        let mut sessions = Vec::new();
        for project in projects {
            Self::entries(
                &project,
                args.include_subagents.then_some(&mut sessions),
                Some(&mut files),
            )?;
        }
        // The second Python glob follows every top-level transcript.
        for session in sessions {
            Self::entries(&session.join("subagents"), None, Some(&mut files))?;
        }
        let mut result = Self {
            sessions: Vec::new(),
            shared: json!({"notes":{},"denials":{},"hook_latency":{}}),
        };
        let window = clock.window();
        for path in files {
            let metadata = match fs::metadata(&path) {
                Ok(value) => value,
                Err(_) => continue,
            };
            let name = path.file_name()?.to_str()?;
            if !clock.includes_mtime(&metadata)?
                || args.exclude_session.iter().any(|skip| name.contains(skip))
            {
                continue;
            }
            let mut measured = OverheadProcess::with_explicit(&path, &metadata, |file| {
                OverheadSession::measure_with(path.to_str()?, roots, &window, |visit| {
                    Self::scan(BufReader::new(file), OverheadProcess::BUFFER_LIMIT, visit)
                })
            })?;
            result.merge(&mut measured["shared"])?;
            if measured["row"]["assistant_turns"].as_i64()? >= args.min_turns {
                result
                    .sessions
                    .push(OverheadAggregate::session_fields(&measured["row"])?);
            }
        }
        Some(result)
    }
    pub(crate) fn timings(path: &Path) -> Option<crate::python_json::Value> {
        let Ok(metadata) = fs::metadata(path) else {
            return OverheadTimings::read("");
        };
        OverheadProcess::with_explicit(path, &metadata, |file| {
            OverheadTimings::read_with(|visit| {
                Self::scan(BufReader::new(file), OverheadProcess::BUFFER_LIMIT, visit)
            })
        })
    }
    // Split before lossy decoding so UTF-8 sequences spanning buffers stay intact.
    // Adjacent CR/LF delimiters create no records, just like blank JSONL lines.
    fn scan(
        mut input: impl BufRead,
        limit: usize,
        visit: &mut dyn FnMut(&str) -> Option<()>,
    ) -> Option<()> {
        let mut pending = Vec::new();
        loop {
            let bytes = input.fill_buf().ok()?;
            if bytes.is_empty() {
                if !pending.is_empty() {
                    visit(&String::from_utf8_lossy(&pending))?;
                }
                return Some(());
            }
            let end = bytes.iter().position(|&b| b == b'\n' || b == b'\r');
            let len = end.unwrap_or(bytes.len());
            if pending.len().checked_add(len)? > limit {
                return None;
            }
            if end.is_some() && pending.is_empty() {
                if len > 0 {
                    visit(&String::from_utf8_lossy(&bytes[..len]))?;
                }
            } else {
                pending.extend_from_slice(&bytes[..len]);
                if end.is_some() {
                    visit(&String::from_utf8_lossy(&pending))?;
                    pending.clear();
                }
            }
            input.consume(len + usize::from(end.is_some()));
        }
    }
    fn entries(
        path: &Path,
        mut directories: Option<&mut Vec<PathBuf>>,
        mut transcripts: Option<&mut Vec<PathBuf>>,
    ) -> Option<()> {
        let Ok(entries) = fs::read_dir(path) else {
            return Some(());
        };
        for entry in entries {
            let entry = entry.ok()?;
            let name = entry.file_name();
            if name.as_bytes().starts_with(b".") {
                continue;
            }
            if let Some(files) = transcripts.as_mut() {
                if name.as_bytes().ends_with(b".jsonl") {
                    files.push(entry.path());
                }
            }
            if let Some(dirs) = directories.as_mut() {
                let child = entry.path();
                if child.is_dir() {
                    dirs.push(child);
                }
            }
        }
        Some(())
    }
    fn merge(&mut self, delta: &mut Value) -> Option<()> {
        for name in ["notes", "denials"] {
            for (key, value) in delta[name].as_object()? {
                let count = self.shared[name][key]
                    .as_i64()
                    .unwrap_or(0)
                    .checked_add(value.as_i64()?)?;
                self.shared[name][key] = json!(count);
            }
        }
        let latency = self.shared["hook_latency"].as_object_mut()?;
        for (key, values) in delta["hook_latency"].as_object_mut()? {
            let samples = values.as_array_mut()?;
            if let Some(previous) = latency.get_mut(key) {
                previous.as_array_mut()?.append(samples);
            } else {
                latency.insert(key.clone(), Value::Array(std::mem::take(samples)));
            }
        }
        Some(())
    }
}

#[test]
fn transcript_chunks_preserve_unicode_newlines_and_abort_on_refusal() {
    let bytes = "기록\r\nx\ry\n마지막".as_bytes();
    for width in 1..=bytes.len() {
        let mut rows = Vec::new();
        OverheadCollection::scan(BufReader::with_capacity(width, bytes), 9, &mut |line| {
            rows.push(line.to_owned());
            Some(())
        })
        .unwrap();
        assert_eq!(rows, ["기록", "x", "y", "마지막"]);
    }
    let mut seen = Vec::new();
    let input = BufReader::with_capacity(2, b"a\r\xff\n1234".as_slice());
    let result = OverheadCollection::scan(input, 3, &mut |line| {
        seen.push(line.to_owned());
        Some(())
    });
    assert!(result.is_none());
    assert_eq!(seen, ["a", "\u{fffd}"]);
    let mut calls = 0;
    let result = OverheadCollection::scan(b"a\nb".as_slice(), 1, &mut |_| {
        calls += 1;
        None
    });
    assert!(result.is_none());
    assert_eq!(calls, 1);
}

#[test]
fn transcript_changed_while_counting_cannot_publish_a_partial_tally() {
    use std::io::Write;

    let path = std::env::temp_dir().join(format!("moru-tally-{}.jsonl", std::process::id()));
    let mut writer = fs::OpenOptions::new()
        .append(true)
        .create_new(true)
        .open(&path)
        .unwrap();
    writer.write_all(b"{}\n").unwrap();
    let before = writer.metadata().unwrap();
    let mut consumed = false;
    let result = OverheadProcess::with_explicit(&path, &before, |file| {
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes).unwrap();
        assert_eq!(bytes, b"{}\n");
        consumed = true;
        writer.write_all(b"{}\n").unwrap();
        Some(1)
    });
    fs::remove_file(path).unwrap();
    assert!(consumed);
    assert_eq!(result, None);
}

#[test]
fn latency_transfer_preserves_order_and_rejects_malformed_samples() {
    let mut report = OverheadCollection {
        sessions: vec![],
        shared: json!({"notes":{},"denials":{},"hook_latency":{}}),
    };
    let mut first = json!({"notes":{"a":1},"denials":{},"hook_latency":{"hook":[2,1]}});
    report.merge(&mut first).unwrap();
    assert_eq!(first["hook_latency"]["hook"], json!([]));
    let mut next = json!({"notes":{"a":2},"denials":{},"hook_latency":{"hook":[3]}});
    report.merge(&mut next).unwrap();
    assert_eq!(report.shared["hook_latency"]["hook"], json!([2, 1, 3]));
    assert_eq!(report.shared["notes"]["a"], 3);
    next["hook_latency"]["hook"] = Value::Null;
    assert!(report.merge(&mut next).is_none());
}

#[test]
fn project_scan_separates_hidden_entries_and_follows_directory_names() {
    let root = std::env::temp_dir().join(format!("moru-overhead-scan-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    fs::create_dir(root.join("session")).unwrap();
    fs::create_dir(root.join(".hidden")).unwrap();
    for file in ["a.jsonl", ".hidden.jsonl", "a.jsonl.bak"] {
        fs::write(root.join(file), b"").unwrap();
    }
    let (mut dirs, mut files) = (Vec::new(), Vec::new());
    OverheadCollection::entries(&root, Some(&mut dirs), Some(&mut files)).unwrap();
    assert_eq!(dirs, vec![root.join("session")]);
    assert_eq!(files, vec![root.join("a.jsonl")]);
    fs::remove_dir_all(root).unwrap();
}
