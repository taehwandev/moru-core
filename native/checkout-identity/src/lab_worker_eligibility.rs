//! owner: linked Lab worker reuse eligibility; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_lab_worker.py, test_agent_lab_worker_policy_native.py;
//! verification: rustfmt and focused Lab worker tests.

use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=256).contains(&rows.len()) {
        return None;
    }
    let mut indices = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let fields = row.as_object()?;
        if fields.len() != 4 {
            return None;
        }
        let lab = fields.get("lab")?.as_bool()?;
        let agent_matches = fields.get("agent_matches")?.as_bool()?;
        let idle = fields.get("idle")?.as_bool()?;
        let typing = fields.get("typing")?.as_bool()?;
        if !lab && agent_matches && idle && !typing {
            indices.push(index);
        }
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn excludes_exited_agents_and_declines_numeric_flags() {
        let idle = json!({"lab":false,"agent_matches":true,"idle":true,"typing":false});
        let mut input = json!({"rows":[idle,idle]});
        input["rows"][0]["agent_matches"] = json!(false);
        assert_eq!(select(&input), Some(json!({"indices":[1]})));
        input["rows"][0]["typing"] = json!(0);
        assert!(select(&input).is_none());
    }
}
