//! owner: HQ archive sub-request closure link selection;
//! allowed imports: serde_json; forbidden imports: filesystem, environment, process execution;
//! callers/tests: agent_hq_archive, test_agent_hq_archive_policy_native;
//! verification: focused HQ archive tests and rustfmt.

use serde_json::{json, Value};

// Order is part of the edge numbering used by the closure witness.
const LINKS: [&str; 5] = [
    "runId",
    "inboxId",
    "previousRunId",
    "parentRunId",
    "parentHqRunId",
];

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let rows = fields.get("rows")?.as_array()?;
    if fields.len() != 1 || !(2..=4096).contains(&rows.len()) {
        return None;
    }
    let mut edges = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let flags = row.as_object()?;
        if flags.len() != LINKS.len() {
            return None;
        }
        for field in LINKS {
            if flags.get(field)?.as_bool()? {
                edges.push((index, field));
            }
        }
    }
    Some(json!({"edges": edges}))
}
