//! owner: role/domain recall eligibility; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, processes;
//! callers/tests: agent_project_memory.py, test_agent_project_memory_policy_native.py;
//! verification: rustfmt and focused project memory tests.
use serde_json::{json, Value};

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 2 {
        return None;
    }
    let scope = fields.get("scope")?.as_str()?;
    let rows = fields.get("rows")?.as_array()?;
    let mut mask = String::with_capacity(rows.len());
    for row in rows {
        let row = row.as_object()?;
        if row.len() != 5 {
            return None;
        }
        let candidate = row.get("scope")?.as_str()?;
        let status = row.get("status")?.as_str()?;
        let analysis = row.get("analysis")?.as_bool()?;
        let project_source = row.get("project_source")?.as_bool()?;
        let backed = row.get("backed")?.as_bool()?;
        let eligible =
            candidate == scope && status != "pending" && !analysis && project_source && backed;
        mask.push(if eligible { '1' } else { '0' });
    }
    Some(json!({"mask": mask}))
}
