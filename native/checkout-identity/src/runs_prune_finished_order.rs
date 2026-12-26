//! owner: stable newest-first finished run ordering; allowed imports: std and serde_json;
//! forbidden imports: filesystem, clocks, processes and deletion;
//! callers/tests: completion_process and test_runs_prune_policy_native;
//! verification: focused retention tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn rank(payload: &Value) -> Option<Value> {
    let rows = payload.get("mtimes")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 4096 {
        return None;
    }
    let times = rows.iter().map(Value::as_f64).collect::<Option<Vec<_>>>()?;
    if !times.iter().all(|t| t.is_finite()) {
        return None;
    }
    let mut order: Vec<_> = (0..times.len()).collect();
    // Stable comparison keeps input order for ties, including signed zero.
    order.sort_by(|&a, &b| times[b].partial_cmp(&times[a]).unwrap());
    Some(json!({"order": order}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ties_keep_inventory_order() {
        assert_eq!(
            rank(&json!({"mtimes":[-0.0,2.5,0.0,2.5]})),
            Some(json!({"order":[1,3,0,2]}))
        );
        assert_eq!(rank(&json!({"mtimes":[true]})), None);
    }
}
