//! owner: bounded read-only skill-learning backlog summary.
//! allowed imports: std filesystem/time, JSON, Python whitespace, OverheadStamp.
//! forbidden imports: writes, locks, authority decisions, network, task content.
//! callers/tests: completion probe, agent_skill_backlog, test_agent_skill_backlog.
//! verification: stage counts, MAX_SCANNED cap, UTC aging, tie order, unsafe IDs.
use crate::{overhead_stamp::OverheadStamp, text::Text};
use serde_json::{json, Value};
use std::{
    ffi::OsStr,
    fs,
    os::unix::ffi::OsStrExt,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_SCANNED: usize = 200;
const DAY_MICROS: i64 = 86_400_000_000;
const UNIX_EPOCH_ORDINAL: i64 = 719_163;

pub(super) struct SkillBacklog;

impl SkillBacklog {
    pub(super) fn summary(payload: &Value) -> Option<Value> {
        let root = payload.get("state_root")?.as_str()?;
        if root.is_empty() || root.contains('\0') {
            return None;
        }
        let state_root = Path::new(root);
        if !state_root.is_absolute() {
            return None;
        }
        let now_ticks = Self::now_utc_ticks()?;
        let mut summary = Self::summary_at(state_root, now_ticks)?;
        if payload.get("include_notice").and_then(Value::as_bool) == Some(true) {
            summary["notice"] = Value::from(Self::format_notice(&summary)?);
        }
        Some(summary)
    }

    fn summary_at(state_root: &Path, now_ticks: i64) -> Option<Value> {
        let observed = Self::count_json_entries(&state_root.join("skill-learning/observations"));
        let (queued, queued_oldest) = Self::scan_stage(state_root, "review-queue")?;
        let (staged, staged_oldest) = Self::scan_stage(state_root, "staged")?;
        let oldest = Self::older(queued_oldest, staged_oldest);
        let (oldest_age_days, oldest_candidate) = match oldest {
            Some((when_ticks, candidate)) => {
                let age = now_ticks
                    .checked_sub(when_ticks)?
                    .div_euclid(DAY_MICROS)
                    .max(0);
                (Value::from(age), candidate)
            }
            None => (Value::Null, String::new()),
        };
        Some(json!({
            "observed": observed,
            "queued": queued,
            "staged": staged,
            "waiting": queued + staged,
            "oldest_age_days": oldest_age_days,
            "oldest_candidate": oldest_candidate,
        }))
    }

    fn format_notice(summary: &Value) -> Option<String> {
        if summary["waiting"].as_u64()? == 0 {
            return Some(String::new());
        }
        let queued = summary["queued"].as_u64()?;
        let staged = summary["staged"].as_u64()?;
        let observed = summary["observed"].as_u64()?;
        let mut line = format!(
            "Skill learning backlog: {queued} awaiting review, \
             {staged} staged, {observed} observations retained"
        );
        if let Some(days) = summary["oldest_age_days"].as_i64() {
            line.push_str(&format!("; oldest {days}d"));
            let candidate = summary["oldest_candidate"].as_str()?;
            if !candidate.is_empty() {
                line.push_str(&format!(" (candidate {candidate})"));
            }
        }
        line.push_str("; run skill-review to drain it");
        Some(line)
    }

    fn count_json_entries(directory: &Path) -> usize {
        let Ok(entries) = fs::read_dir(directory) else {
            return 0;
        };
        entries
            .filter_map(Result::ok)
            .filter(|entry| Self::is_json_name(&entry.file_name()))
            .count()
    }

    fn scan_stage(state_root: &Path, stage: &str) -> Option<(usize, Option<(i64, String)>)> {
        let directory = state_root.join("skill-learning").join(stage);
        let paths = Self::iter_records(&directory)?;
        let mut count = 0usize;
        let mut oldest: Option<(i64, String)> = None;
        for path in paths {
            count += 1;
            let Some(payload) = Self::read_json_object(&path)? else {
                continue;
            };
            let Some(when_ticks) = Self::parse_queued_at(payload.get("queued_at"))? else {
                continue;
            };
            let candidate = Self::safe_candidate_id(payload.get("candidate_id"));
            if oldest
                .as_ref()
                .map_or(true, |(best_ticks, _)| when_ticks < *best_ticks)
            {
                oldest = Some((when_ticks, candidate));
            }
        }
        Some((count, oldest))
    }

    fn iter_records(directory: &Path) -> Option<Vec<PathBuf>> {
        let Ok(entries) = fs::read_dir(directory) else {
            return Some(Vec::new());
        };
        let mut paths = Vec::new();
        for entry in entries {
            let Ok(entry) = entry else {
                return Some(Vec::new());
            };
            let name = entry.file_name();
            if !Self::is_json_name(&name) {
                continue;
            }
            if name.to_str().is_none() {
                return None;
            }
            paths.push(entry.path());
        }
        paths.sort();
        paths.truncate(MAX_SCANNED);
        Some(paths)
    }

    fn read_json_object(path: &Path) -> Option<Option<serde_json::Map<String, Value>>> {
        let Ok(bytes) = fs::read(path) else {
            return Some(None);
        };
        let Ok(text) = std::str::from_utf8(&bytes) else {
            // Python read_json catches OSError and JSONDecodeError, not UnicodeDecodeError.
            return None;
        };
        let Ok(value) = serde_json::from_str::<Value>(text) else {
            return if text.contains("NaN") || text.contains("Infinity") {
                None
            } else {
                Some(None)
            };
        };
        Some(value.as_object().cloned())
    }

    fn parse_queued_at(value: Option<&Value>) -> Option<Option<i64>> {
        let Some(raw) = value.and_then(Value::as_str) else {
            return Some(None);
        };
        let trimmed = Text::py_strip(raw);
        if trimmed.is_empty() {
            return Some(None);
        }
        let parsed = OverheadStamp::parse(trimmed)?;
        Some(parsed.map(|stamp| stamp.ticks()))
    }

    fn safe_candidate_id(value: Option<&Value>) -> String {
        let raw = match value {
            Some(Value::String(text)) => text.clone(),
            Some(Value::Number(number)) => {
                if number.as_i64() == Some(0) || number.as_u64() == Some(0) {
                    String::new()
                } else {
                    number.to_string()
                }
            }
            _ => String::new(),
        };
        if Self::is_candidate_id(&raw) {
            raw
        } else {
            String::new()
        }
    }

    fn is_candidate_id(value: &str) -> bool {
        value.len() == 16
            && value
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn is_json_name(name: &OsStr) -> bool {
        name.as_bytes().ends_with(b".json")
    }

    fn older(left: Option<(i64, String)>, right: Option<(i64, String)>) -> Option<(i64, String)> {
        match (left, right) {
            (None, other) | (other, None) => other,
            (Some(left), Some(right)) => Some(if left.0 <= right.0 { left } else { right }),
        }
    }

    fn now_utc_ticks() -> Option<i64> {
        let duration = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
        let secs = i64::try_from(duration.as_secs()).ok()?;
        UNIX_EPOCH_ORDINAL
            .checked_mul(DAY_MICROS)?
            .checked_add(secs.checked_mul(1_000_000)?)?
            .checked_add(i64::from(duration.subsec_micros()))
    }
}

#[cfg(test)]
#[path = "skill_backlog_tests.rs"]
mod tests;
