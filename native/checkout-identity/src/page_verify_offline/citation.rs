//! owner: captured step and timeline citation validation; allowed imports: JSON values and sets;
//! forbidden imports: prompt, provider, browser, filesystem and network I/O;
//! callers/tests: judge_loaded via the guarded offline probe and focused caller fixtures;
//! verification: exact step membership and existing timeline-prefix semantics.

use serde_json::Value;
use std::collections::HashSet;

pub(super) fn flags(
    labels: &[String],
    has_timeline: bool,
    citations: &[Value],
) -> Option<Vec<bool>> {
    let known: HashSet<&str> = labels.iter().map(String::as_str).collect();
    citations
        .iter()
        .map(|citation| match citation {
            Value::Null => Some(true),
            Value::String(label) => Some(
                known.contains(label.as_str()) || (has_timeline && label.starts_with("timeline")),
            ),
            _ => None,
        })
        .collect()
}
