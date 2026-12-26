//! owner: compact experience evaluation case differences;
//! allowed imports: std collections, serde_json, ExperienceTotals;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: agent_experience_eval, test_agent_experience_eval_policy_native;
//! verification: focused experience evaluation tests and rustfmt.

use super::experience_eval_totals::ExperienceTotals;
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn ranks(value: &Value) -> Option<BTreeSet<u64>> {
    value.as_array()?.iter().map(Value::as_u64).collect()
}

pub(super) fn evaluate(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=4096).contains(&rows.len()) {
        return None;
    }
    let mut counts = Vec::new();
    let mut differences = Vec::new();
    let mut remaining = 32768usize;
    for row in rows {
        let [listing, rendered, expected, chars] = row.as_array()?.as_slice() else {
            return None;
        };
        let n = rendered.as_array()?.len();
        remaining = remaining
            .checked_sub(n)?
            .checked_sub(expected.as_array()?.len())?;
        let selected = ranks(rendered)?;
        let relevant = ranks(expected)?;
        if selected.len() != n {
            return None;
        }
        let extras: Vec<_> = selected.difference(&relevant).copied().collect();
        let missed: Vec<_> = relevant.difference(&selected).copied().collect();
        counts.push(json!([listing, n - extras.len(), n, relevant.len(), chars]));
        differences.push((extras, missed));
    }
    let totals = ExperienceTotals::aggregate(&json!({"rows": counts}))?;
    Some(json!({"totals": totals, "differences": differences}))
}
