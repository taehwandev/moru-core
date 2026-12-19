//! owner: captured timeline projection; allowed imports: typed JSON, formatting and arithmetic;
//! forbidden imports: browser, provider, filesystem and network I/O;
//! callers/tests: judge_loaded through evidence_view and timeline_text, timeline_tests;
//! verification: deduplication before truncation, bounded Unicode text and final sample retention.

use serde_json::{json, Value};
use std::fmt::Write;

fn timestamp(sample: &Value) -> Option<&Value> {
    if let Some(seconds) = sample.get("seconds") {
        return seconds.is_string().then_some(seconds);
    }
    let t = sample.get("t")?;
    let n = t.as_f64()?;
    ((0.0..=86_400.0).contains(&n) && (n * 10.0).round() / 10.0 == n).then_some(t)
}

pub(super) fn render(samples: &[Value]) -> Option<Value> {
    if samples.len() > 4096 {
        return None;
    }
    let mut changes = Vec::new();
    let mut previous = None;
    for (index, sample) in samples.iter().enumerate() {
        let fields = sample.as_object()?;
        if fields.len() != 2 {
            return None;
        }
        let seconds = timestamp(sample)?;
        // Only point directly at an earlier literal. The original timestamp
        // still belongs to this row, even when a previous scene returns.
        let (position, source) = if let Some(reference) = fields.get("text_ref") {
            let position = usize::try_from(reference.as_u64()?).ok()?;
            (position, samples.get(..index)?.get(position)?.as_object()?)
        } else {
            (index, fields)
        };
        // Excerpts identify full texts by their first occurrence. A different
        // suffix still counts as a change when the displayed characters match.
        let (text, identity) = if let Some(excerpt) = source.get("excerpt") {
            let text = excerpt.as_str()?;
            if text.chars().take(161).count() != 160 {
                return None;
            }
            (text, Some(position))
        } else {
            match source.get("text")? {
                Value::Null if position == index && previous.is_none() => continue,
                value => (value.as_str()?, None),
            }
        };
        if previous == Some((text, identity)) {
            continue;
        }
        changes.push((seconds, text));
        previous = Some((text, identity));
    }
    let length = changes.len();
    if length == 0 {
        return Some(json!({"text": "(none)"}));
    }
    // Thin full-text changes before formatting timestamps or copying excerpts.
    let mut rendered = String::new();
    for slot in 0..length.min(70) {
        let index = if length <= 70 {
            slot
        } else {
            ((slot * (length - 1)) as f64 / 69.0).round_ties_even() as usize
        };
        let (seconds, text) = changes[index];
        if slot > 0 {
            rendered.push('\n');
        }
        match seconds {
            Value::String(label) => write!(rendered, "- {label}s: "),
            Value::Number(n) if n.is_f64() => write!(rendered, "- {:.1}s: ", n.as_f64()?),
            Value::Number(n) => write!(rendered, "- {n}s: "),
            _ => return None,
        }
        .ok()?;
        rendered.extend(text.chars().take(160));
    }
    Some(json!({"text": rendered}))
}

#[cfg(test)]
#[path = "timeline_tests.rs"]
mod tests;
