//! owner: checked work-card partition; allowed imports: work_cards_policy, serde_json;
//! forbidden imports: SQLite, filesystem, process, environment;
//! callers/tests: agent_work_cards.py, test_agent_work_cards_policy_native.py;
//! verification: rustfmt and focused work-card tests.
use super::work_cards_policy::WorkCardsPolicy;
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let rows = fields.get("rows")?.as_array()?;
    if fields.len() != 1 || !(2..=20).contains(&rows.len()) {
        return None;
    }
    let mut live = Vec::new();
    let mut stale = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let verdict = WorkCardsPolicy::probe("work-cards-stale-state", row)?;
        match verdict.get("settled_state")?.as_str()? {
            "" => live.push(index),
            state @ ("done" | "cancelled") => stale.push((index, state.to_owned())),
            _ => return None,
        }
    }
    Some(json!({"live": live, "stale": stale}))
}
