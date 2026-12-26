//! owner: incomplete session scan coverage; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, process, registry;
//! callers/tests: agent_runtime_session.py, test_agent_next_action_phase2_native.py;
//! verification: rustfmt and focused session lookup tests.
use serde_json::{json, Value};

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let count = fields.get("count")?.as_u64()?;
    let parent = fields.get("parent")?.as_array()?;
    let isolated = fields.get("isolated")?.as_array()?;
    if fields.len() != 3 || !(1..=1024).contains(&count) {
        return None;
    }
    if parent.len() > 1024 || isolated.len() > 1024 {
        return None;
    }
    let mut covered = vec![false; count as usize];
    for slot in parent.iter().chain(isolated) {
        let index = slot.as_u64()?;
        if index >= count {
            return None;
        }
        covered[index as usize] = true;
    }
    Some(json!({"covered": covered.iter().all(|seen| *seen)}))
}
