//! owner: standalone structural deletion selection; allowed imports: serde_json, structure_net_deletions;
//! forbidden imports: Git, filesystem, process;
//! callers/tests: agent_review_structure.py, test_agent_structure_check_policy_native.py;
//! verification: rustfmt and focused structure tests.

use super::structure_net_deletions::StructureNetDeletions;
use serde_json::{json, Value};

pub(super) fn select(payload: &Value) -> Option<Value> {
    let rows = payload.get("rows")?.as_array()?;
    if rows.len() > 2048 || payload.as_object()?.len() != 2 {
        return None;
    }
    let mut counts = Vec::new();
    let mut positions = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let [excluded, added, removed] = row.as_array()?.as_slice() else {
            return None;
        };
        if excluded.as_bool()? || added.is_null() || removed.is_null() {
            continue;
        }
        counts.push([added.as_i64()?, removed.as_i64()?]);
        positions.push(index);
    }
    let limit = payload.get("limit")?.as_i64()?;
    let hits = StructureNetDeletions::findings(&json!({
        "positions": true, "counts": counts, "limit": limit
    }))?;
    let mut indices = Vec::new();
    for hit in hits.get("indices")?.as_array()? {
        indices.push(*positions.get(usize::try_from(hit.as_u64()?).ok()?)?);
    }
    Some(json!({"indices": indices}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn original_positions_survive_exclusions_and_binary_rows() {
        let input =
            json!({"limit":50,"rows":[[true,0,90],[false,null,80],[false,1,50],[false,1,51]]});
        assert_eq!(select(&input), Some(json!({"indices":[3]})));
    }
}
