//! owner: threshold projection of structural net-deletion findings.
//! allowed imports: JSON and standard-library arithmetic.
//! forbidden imports: filesystem, Git, sample output and review decisions.
//! callers/tests: batched structure source selection and parity fixtures.
//! verification: inclusive threshold, path ordering and overflow fallback.
use serde_json::{json, Value};

pub(super) struct StructureNetDeletions;

impl StructureNetDeletions {
    pub(super) fn findings(input: &Value) -> Option<Value> {
        let limit = input.get("limit")?.as_i64()?;
        let rows = input.get("counts")?.as_array()?;
        if input.get("positions") == Some(&Value::Bool(true)) {
            let mut indices = Vec::new();
            for (index, row) in rows.iter().enumerate() {
                let [added, removed] = row.as_array()?.as_slice() else {
                    return None;
                };
                if removed.as_i64()?.checked_sub(added.as_i64()?)? >= limit {
                    indices.push(index);
                }
            }
            return Some(json!({"indices":indices}));
        }
        let mut findings = Vec::new();
        for row in rows {
            let path = row.get(0)?.as_str()?;
            let additions = row.get(1)?.as_i64()?;
            let deletions = row.get(2)?.as_i64()?;
            let net = deletions.checked_sub(additions)?;
            if net >= limit {
                findings.push((path, additions, deletions, net));
            }
        }
        findings.sort_by(|left, right| left.0.cmp(right.0));
        Some(json!(findings
            .into_iter()
            .map(|(path, additions, deletions, net)| {
                json!({"path": path, "additions": additions, "deletions": deletions, "net": net})
            })
            .collect::<Vec<_>>()))
    }
}

#[cfg(test)]
#[test]
fn compact_positions_include_the_boundary_and_reject_overflow() {
    let mut request = json!({"positions":true, "limit":5, "counts":[[0,4],[2,7],[0,6]]});
    assert_eq!(
        StructureNetDeletions::findings(&request),
        Some(json!({"indices":[1,2]}))
    );
    request["counts"][0] = json!([-1, i64::MAX]);
    assert!(StructureNetDeletions::findings(&request).is_none());
}
