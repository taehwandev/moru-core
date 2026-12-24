//! owner: OverheadSession; allowed imports: JSON, timestamp/number helpers, OverheadHooks;
//! forbidden imports: file/process/network I/O; callers/tests: overhead native adapter;
//! verification: per-session rows, deduplication, windows and whole-call decline parity.
#[path = "overhead_session_number.rs"]
mod number;
use crate::overhead_stamp::OverheadStamp;
use crate::{
    overhead_hooks::OverheadHooks,
    python_json::{Object, ParseOutcome, PythonJson, Value},
};
use number::SessionNumber;
use serde_json::{json, Value as Json};
use std::{cmp::Ordering, collections::HashSet};
pub(crate) struct OverheadSession;
struct Tally<'a> {
    roots: &'a [String],
    row: Json,
    shared: Json,
    messages: HashSet<String>,
    tools: HashSet<String>,
    first: Option<OverheadStamp>,
    last: Option<OverheadStamp>,
    since: Option<OverheadStamp>,
    until: Option<OverheadStamp>,
}
impl OverheadSession {
    pub(crate) fn measure(
        path: &str,
        text: &str,
        roots: &[String],
        window: &[Json],
    ) -> Option<Json> {
        Self::measure_with(path, roots, window, |visit| {
            text.split('\n').try_for_each(visit)
        })
    }
    pub(crate) fn measure_with(
        path: &str,
        roots: &[String],
        window: &[Json],
        feed: impl FnOnce(&mut dyn FnMut(&str) -> Option<()>) -> Option<()>,
    ) -> Option<Json> {
        if window.len() != 2 {
            return None;
        }
        let mut tally = Tally {
            roots,
            row: Self::row(path),
            shared: json!({"notes":{},"denials":{},"hook_latency":{}}),
            messages: HashSet::new(),
            tools: HashSet::new(),
            first: None,
            last: None,
            since: Self::window(&window[0])?,
            until: Self::window(&window[1])?,
        };
        feed(&mut |line| {
            let entry = match PythonJson::parse_outcome(line) {
                ParseOutcome::Value(value) => value,
                ParseOutcome::Unsupported => return None,
                ParseOutcome::Invalid => {
                    // JSONDecodeError is skipped; digit-conversion ValueError escapes Python.
                    let error = PythonJson::error(line)?;
                    if !error.ends_with(')') || !error.contains(" (char ") {
                        return None;
                    }
                    return Some(());
                }
            };
            if entry.is_object() {
                tally.add(&entry)?;
            }
            Some(())
        })?;
        // Keep the original key positions and move each timestamp into the row only once.
        if let Some(first) = tally.first {
            tally.row["first_ts"] = Json::String(first.iso);
            tally.row["last_ts"] = Json::String(tally.last?.iso);
        }
        let mut total = 0i64;
        for field in [
            "tok_input",
            "tok_cache_read",
            "tok_cache_create",
            "tok_output",
        ] {
            total = total.checked_add(tally.row[field].as_i64()?)?;
        }
        tally.row["tok_total"] = json!(total);
        tally.row["moru_injected_tokens_est"] =
            json!(tally.row["moru_injected_chars"].as_i64()?.div_euclid(4));
        tally.row["moru_core"] = json!(tally.row["cwd"]
            .as_str()
            .is_some_and(|cwd| !cwd.is_empty() && roots.iter().any(|root| cwd.starts_with(root))));
        let mut result = json!({});
        result["row"] = tally.row;
        result["shared"] = tally.shared;
        Some(result)
    }
    fn window(value: &Json) -> Option<Option<OverheadStamp>> {
        if value.is_null() {
            return Some(None);
        }
        Some(Some(OverheadStamp::parse(value.as_str()?)??))
    }
    fn row(path: &str) -> Json {
        let basename = |s: &str| s.rsplit('/').next().unwrap_or("").to_owned();
        let parent = path.rsplit_once('/').map_or("", |(p, _)| p);
        let parent = if parent.chars().all(|c| c == '/') {
            parent
        } else {
            parent.trim_end_matches('/')
        };
        let mut row = json!({});
        for name in [
            "assistant_turns",
            "user_prompts",
            "tool_calls",
            "lifecycle_total",
            "policy_notes",
            "hook_denials",
            "moru_hook_denials",
            "stop_hook_blocks",
            "guidance_reads",
            "guidance_bash_reads",
            "tok_input",
            "tok_cache_read",
            "tok_cache_create",
            "tok_output",
            "moru_injected_chars",
            "moru_injected_events",
        ] {
            row[name] = json!(0);
        }
        for (name, value) in [
            ("file", json!(basename(path))),
            ("project_dir", json!(basename(parent))),
            ("cwd", Json::Null),
            ("first_ts", Json::Null),
            ("last_ts", Json::Null),
            ("tools", json!({})),
            ("lifecycle_calls", json!({})),
        ] {
            row[name] = value;
        }
        row
    }
}
impl Tally<'_> {
    fn add(&mut self, entry: &Value) -> Option<()> {
        if self.row["cwd"].as_str().is_none_or(str::is_empty) {
            if let Some(cwd) = entry["cwd"].as_str() {
                self.row["cwd"] = json!(cwd);
            }
        }
        if PythonJson::truthy(&entry["timestamp"]) {
            if let Some(stamp) = OverheadStamp::parse(&PythonJson::string(&entry["timestamp"]))? {
                // Comparing naive and aware datetimes raises TypeError. The
                // reader skips only this entry, after recording its cwd.
                if [
                    self.since.as_ref(),
                    self.until.as_ref(),
                    self.first.as_ref(),
                ]
                .into_iter()
                .flatten()
                .any(|other| stamp.aware() != other.aware())
                {
                    return Some(());
                }
                if let Some(since) = &self.since {
                    if stamp.compare(since)? == Ordering::Less {
                        return Some(());
                    }
                }
                if let Some(until) = &self.until {
                    if stamp.compare(until)? == Ordering::Greater {
                        return Some(());
                    }
                }
                if let Some(first) = &self.first {
                    if stamp.compare(first)? == Ordering::Less {
                        self.first = Some(stamp);
                    } else if stamp.compare(self.last.as_ref()?)? == Ordering::Greater {
                        self.last = Some(stamp);
                    }
                } else {
                    self.first = Some(stamp.clone());
                    self.last = Some(stamp);
                }
            }
        }
        match entry["type"].as_str() {
            Some("assistant") => self.assistant(&entry["message"], &entry["uuid"]),
            Some("user") => OverheadHooks::user(entry, &mut self.row, &mut self.shared),
            Some("attachment") => {
                let empty = Value::Object(Object::new());
                let attachment = if PythonJson::truthy(&entry["attachment"]) {
                    &entry["attachment"]
                } else {
                    &empty
                };
                OverheadHooks::attachment(attachment, &mut self.row, &mut self.shared)
            }
            Some("system") if entry["subtype"].as_str() == Some("stop_hook_summary") => {
                OverheadHooks::stop(entry, &mut self.row, &mut self.shared)
            }
            _ => Some(()),
        }
    }
    fn assistant(&mut self, message: &Value, fallback: &Value) -> Option<()> {
        let empty = Value::Object(Object::new());
        let message = if PythonJson::truthy(message) {
            message
        } else {
            &empty
        };
        // The reference discards this entry's AttributeError and proceeds.
        if !message.is_object() {
            return Some(());
        }
        let id = if PythonJson::truthy(&message["id"]) {
            &message["id"]
        } else {
            fallback
        };
        // Lists and mappings raise TypeError at the Python set lookup. Only
        // this entry ends, leaving the earlier timestamp and cwd intact.
        let Some(identity) = SessionNumber::identity(id) else {
            return Some(());
        };
        if self.messages.insert(identity) {
            self.increment("assistant_turns", 1)?;
            let usage = if PythonJson::truthy(&message["usage"]) {
                &message["usage"]
            } else {
                &empty
            };
            // The message id and turn are already counted before usage.get().
            if !usage.is_object() {
                return Some(());
            }
            for (field, counter) in [
                ("input_tokens", "tok_input"),
                ("cache_read_input_tokens", "tok_cache_read"),
                ("cache_creation_input_tokens", "tok_cache_create"),
                ("output_tokens", "tok_output"),
            ] {
                let Some(count) = SessionNumber::integer(&usage[field])? else {
                    return Some(());
                };
                self.increment(counter, count)?;
            }
        }
        let blocks = match &message["content"] {
            Value::Array(blocks) => blocks.as_slice(),
            Value::String(_) | Value::Object(_) => &[],
            value if !PythonJson::truthy(value) => &[],
            _ => return Some(()),
        };
        for block in blocks {
            if !block.is_object() || block["type"].as_str() != Some("tool_use") {
                continue;
            }
            let Some(tool_id) = SessionNumber::identity(&block["id"]) else {
                return Some(());
            };
            if !self.tools.insert(tool_id) {
                continue;
            }
            let name = if PythonJson::truthy(&block["name"]) {
                if matches!(block["name"], Value::Object(_) | Value::Array(_)) {
                    // The total precedes the unhashable Counter key.
                    return self.increment("tool_calls", 1);
                }
                block["name"].as_str()?
            } else {
                "?"
            };
            let input = if PythonJson::truthy(&block["input"]) {
                &block["input"]
            } else {
                &empty
            };
            if matches!(name, "Read" | "Bash") && !input.is_object() {
                // Python counts the tool before input.get raises AttributeError.
                // No subsequent block is visited until the next message.
                return OverheadHooks::tool(name, &empty, self.roots, &mut self.row);
            }
            OverheadHooks::tool(name, input, self.roots, &mut self.row)?;
        }
        Some(())
    }
    fn increment(&mut self, name: &str, value: i64) -> Option<()> {
        self.row[name] = json!(self.row[name].as_i64()?.checked_add(value)?);
        Some(())
    }
}

#[cfg(test)]
#[path = "overhead_session_tests.rs"]
mod tests;
