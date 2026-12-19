//! owner: OverheadCollection; allowed imports: guarded reader/session tally, aggregate projection, clock, std/JSON;
//! forbidden imports: writes, providers, shell execution; callers/tests: report construction;
//! verification: glob order, hidden/excluded files, subagents and pre-filter shared counters.
use crate::{
    overhead_aggregate::OverheadAggregate, overhead_cli::OverheadCli,
    overhead_clock::OverheadClock, overhead_process::OverheadProcess,
    overhead_session::OverheadSession,
};
use serde_json::{json, Value};
#[path = "overhead_glob.rs"]
mod glob;
use glob::OverheadGlob;
use std::{
    fs,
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
            projects.extend(Self::entries(&base, true)?);
        }
        let mut files = Vec::new();
        for project in &projects {
            files.extend(
                Self::entries(project, false)?
                    .into_iter()
                    .filter(|p| p.extension().is_some_and(|s| s == "jsonl")),
            );
        }
        if args.include_subagents {
            for project in &projects {
                for session in Self::entries(project, true)? {
                    files.extend(
                        Self::entries(&session.join("subagents"), false)?
                            .into_iter()
                            .filter(|p| p.extension().is_some_and(|s| s == "jsonl")),
                    );
                }
            }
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
            let bytes = OverheadProcess::read_explicit(&path, &metadata)?;
            let text = OverheadProcess::decoded_text(&bytes);
            let mut measured = OverheadSession::measure(path.to_str()?, &text, roots, &window)?;
            result.merge(&mut measured["shared"])?;
            if measured["row"]["assistant_turns"].as_i64()? >= args.min_turns {
                result
                    .sessions
                    .push(OverheadAggregate::session_fields(&measured["row"])?);
            }
        }
        Some(result)
    }
    fn entries(path: &Path, directories: bool) -> Option<Vec<PathBuf>> {
        let entries = match fs::read_dir(path) {
            Ok(entries) => entries,
            Err(_) => return Some(Vec::new()),
        };
        let mut result = Vec::new();
        for entry in entries {
            let entry = entry.ok()?;
            let name = entry.file_name();
            if name.as_bytes().starts_with(b".") {
                continue;
            }
            if !directories || entry.path().is_dir() {
                result.push(entry.path());
            }
        }
        Some(result)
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
