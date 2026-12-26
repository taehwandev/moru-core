//! owner: skill delivery recurrence across matched observation gaps;
//! allowed imports: serde_json; forbidden imports: filesystem, Git, process, clock;
//! callers/tests: agent_skill_delivery.py, test_agent_skill_delivery.py;
//! verification: offline recurrence parity tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    let rows = payload.get("deltas_us")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=4096).contains(&rows.len()) {
        return None;
    }
    let mut flags = Vec::with_capacity(rows.len());
    let mut remaining = 32768usize;
    for row in rows {
        if row.is_null() {
            flags.push(None);
            continue;
        }
        let deltas = row.as_array()?;
        remaining = remaining.checked_sub(deltas.len())?;
        let mut later = false;
        for delta in deltas {
            later |= delta.as_i64()? > 0;
        }
        flags.push(Some(later));
    }
    Some(json!({"seen_again": flags}))
}
