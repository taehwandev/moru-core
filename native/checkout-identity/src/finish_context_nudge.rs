//! Owner: successful-finish Claude context nudge evaluation.
//! Allowed imports: crate::finish_context_usage, serde_json, std fs/io/path.
//! Forbidden imports: providers, transcript content output, runtime writes.
//! Callers/tests: agent_finish_context.context_nudge; test_finish_docs_context_native_callers.
//! Verification: focused Python adapter tests and rustfmt --check.

use serde_json::{json, Value};
use std::io;
use std::path::{Path, PathBuf};

pub(super) struct FinishContextNudge;

impl FinishContextNudge {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 5 {
            return None;
        }
        let runtime = obj.get("runtime")?.as_str()?;
        let session_id = obj.get("session_id")?.as_str()?;
        let run_id = obj.get("run_id")?.as_str()?;
        let config_dir = obj.get("config_dir")?.as_str()?;
        let threshold = obj.get("threshold")?.as_u64()?;
        if runtime != "claude" || !Self::is_safe_id(session_id) || !Self::is_run_id(run_id) {
            return Some(json!({"nudge": ""}));
        }
        let Some(transcript) = Self::unique_transcript(Path::new(config_dir), session_id) else {
            return Some(json!({"nudge": ""}));
        };
        let tokens = match crate::finish_context_usage::read(&transcript) {
            Ok(value) => value,
            Err(err) if err.kind() == io::ErrorKind::InvalidData => return None,
            Err(_) => return Some(json!({"nudge": ""})),
        };
        let nudge = match tokens {
            Some(count) if count >= u128::from(threshold) => format!(
                "For the user: next unrelated work -> new session or /compact; related follow-up -> keep, or rotate with start --continue-from {run_id}."
            ),
            _ => String::new(),
        };
        Some(json!({"nudge": nudge}))
    }

    fn is_safe_id(value: &str) -> bool {
        !value.is_empty()
            && value.len() <= 128
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    }

    fn is_run_id(value: &str) -> bool {
        value.len() == 32
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn unique_transcript(config_dir: &Path, session_id: &str) -> Option<PathBuf> {
        let projects = config_dir.join("projects");
        let entries = std::fs::read_dir(&projects).ok()?;
        let filename = format!("{session_id}.jsonl");
        let mut found = None;
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let candidate = path.join(&filename);
            if candidate.exists() {
                if found.is_some() {
                    return None;
                }
                found = Some(candidate);
            }
        }
        found
    }
}
