//! owner: stable neighbor ordering for general document graph expansion.
//! allowed imports: std and serde_json. forbidden imports: filesystem, process and environment.
//! callers/tests: completion_process, workflow_doc_graph and test_workflow_doc_edge_order.
//! verification: descending weight, lexical ties, stable duplicates and invalid rows.
use serde_json::{json, Value};
use std::cmp::Reverse;

pub(super) fn order(payload: &Value) -> Option<Value> {
    let rows = payload.get("edges")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(2..=2048).contains(&rows.len()) {
        return None;
    }
    let mut keys = Vec::with_capacity(rows.len());
    for row in rows {
        let fields = row.as_array()?;
        if fields.len() != 3 {
            return None;
        }
        let relation = fields[1].as_str()?;
        let target = fields[2].as_str()?;
        if relation.len() > 1024 || target.len() > 4096 {
            return None;
        }
        keys.push((Reverse(fields[0].as_i64()?), relation, target));
    }
    let mut indices: Vec<_> = (0..keys.len()).collect();
    indices.sort_by_key(|&i| keys[i]);
    Some(json!({"order": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranks_stably_and_declines_invalid_weights() {
        let mut payload =
            json!({"edges":[[-1,"a","x"],[2,"b","a"],[2,"a","é"],[2,"a","z"],[2,"a","z"]]});
        assert_eq!(order(&payload), Some(json!({"order":[3,4,2,1,0]})));
        payload["edges"][4][0] = json!(true);
        assert!(order(&payload).is_none());
    }
}
