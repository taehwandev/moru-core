//! owner: retry and resume target selection; allowed imports: serde_json;
//! forbidden imports: filesystem, processes, clocks, environment;
//! callers/tests: agent_scheduler.py, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt and focused scheduler tests.
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let rows = fields.get("rows")?.as_array()?;
    if fields.len() != 1 || !(1..=200).contains(&rows.len()) {
        return None;
    }
    for (index, row) in rows.iter().enumerate() {
        let pair = row.as_array()?;
        if pair.len() != 2 {
            return None;
        }
        let matches = pair[0].as_bool()?;
        let state = pair[1].as_str()?;
        if matches && state == "failed" {
            return Some(json!({"index": index}));
        }
    }
    Some(json!({"index": null}))
}
