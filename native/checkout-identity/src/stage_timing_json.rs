//! Owner: serialization of prepared hook stage timings.
//! Allowed imports: JSON and standard-library formatting.
//! Forbidden imports: clocks, filesystem, subprocesses and hook state.
//! Callers/tests: completion probe, Python timing sink, inline fixtures.
//! Verification: exact Python-compatible spacing and sorted stage names.
use serde_json::{json, Value};

const STAGES: &[&str] = &[
    "doc_graph_build",
    "doc_search",
    "finish_check",
    "git_status",
    "hook_total",
    "lesson_summary",
    "preflight",
    "required_docs",
    "review_attestation",
    "review_reuse_lookup",
    "review_snapshot",
    "review_structure",
    "vibeguard",
    "vibeguard_capability",
    "wikimap_index",
    "wikimap_search",
    "workflow_validate",
];

pub(super) fn encode(payload: &Value) -> Option<Value> {
    let timings = payload.get("timings")?.as_object()?;
    if timings.len() > STAGES.len() {
        return None;
    }
    let mut fields = Vec::with_capacity(timings.len());
    for stage in STAGES {
        if let Some(value) = timings.get(*stage) {
            let millis = value.as_u64().filter(|value| *value < (1 << 53))?;
            fields.push(format!("\"{stage}\": {millis}"));
        }
    }
    if fields.len() != timings.len() {
        return None;
    }
    Some(json!({"encoded": format!("{{{}}}", fields.join(", "))}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_only_known_stage_names_and_bounded_milliseconds() {
        assert_eq!(
            encode(&json!({"timings": {"preflight": 2, "hook_total": 7}})),
            Some(json!({"encoded": "{\"hook_total\": 7, \"preflight\": 2}"}))
        );
        assert_eq!(encode(&json!({"timings": {"other": 1}})), None);
        assert_eq!(encode(&json!({"timings": {"hook_total": -1}})), None);
        assert_eq!(
            encode(&json!({"timings": {"hook_total": 1_u64 << 53}})),
            None
        );
    }
}
