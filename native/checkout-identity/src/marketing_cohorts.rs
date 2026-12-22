//! owner: apparent activation rate across human cohorts and unfiltered traffic;
//! allowed imports: std collections and serde_json; forbidden imports: providers, I/O and campaign text;
//! callers/tests: marketing_decisions, test_marketing_optimizer;
//! verification: legacy pairs, weighted totals, checked arithmetic and six-place ties.
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn apparent(raw: u64, cohorts: &Value) -> Option<Value> {
    let (groups, count) = match cohorts {
        Value::Array(pairs) => (pairs, None),
        Value::Object(packet) if packet.len() == 2 => {
            let rows = packet.get("rows")?.as_u64()?;
            if !(513..=1 << 53).contains(&rows) {
                return None;
            }
            (packet.get("groups")?.as_array()?, Some(rows))
        }
        _ => return None,
    };
    if !(1..=512).contains(&groups.len()) {
        return None;
    }
    // Multiplicity affects both columns. The original raw traffic is counted once.
    let mut visits = raw;
    let mut activations = 0u64;
    let mut remaining = count.unwrap_or(groups.len() as u64);
    let mut seen = HashSet::new();
    for group in groups {
        let (views, clicks, weight) = match group.as_array()?.as_slice() {
            [views, clicks] if count.is_none() => (views.as_u64()?, clicks.as_u64()?, 1),
            [views, clicks, weight] if count.is_some() => {
                let pair = (views.as_u64()?, clicks.as_u64()?);
                if !seen.insert(pair) {
                    return None;
                }
                (pair.0, pair.1, weight.as_u64()?)
            }
            _ => return None,
        };
        if weight == 0 {
            return None;
        }
        remaining = remaining.checked_sub(weight)?;
        visits = visits.checked_add(views.checked_mul(weight)?)?;
        activations = activations.checked_add(clicks.checked_mul(weight)?)?;
    }
    if remaining != 0 || visits.max(activations) > 1 << 53 {
        return None;
    }
    let denominator = visits.max(1);
    let totals = json!([activations, denominator]);
    let Some(rows) = count else {
        return Some(totals);
    };
    let rate = format!("{:.6}", activations as f64 / denominator as f64);
    Some(json!({"rows":rows,"totals":totals,"rate":rate}))
}

#[test]
fn grouped_traffic_charges_multiplicity_and_rejects_partial_or_overflowing_totals() {
    for (clicks, rate) in [(1, "0.007812"), (3, "0.023438")] {
        let data = json!({"rows":4098,"groups":[[0,0,4097],[118,clicks,1]]});
        assert_eq!(
            apparent(10, &data),
            Some(json!({"rows":4098,"totals":[clicks,128],"rate":rate}))
        );
    }
    assert_eq!(
        apparent(10, &json!({"rows":513,"groups":[[2,1,512],[3,2,1]]})).unwrap()["totals"],
        json!([514, 1037])
    );
    for groups in [
        json!([[1, 2, 512]]),
        json!([[1, 2, 514]]),
        json!([[1, 2, 513], [3, 2, 0]]),
        json!([[1, 2, 512], [1, 2, 1]]),
        json!([[1, 2, true]]),
        json!([[u64::MAX, 2, 513]]),
        json!([[0, 1u64 << 53, 513]]),
    ] {
        assert!(apparent(10, &json!({"rows":513,"groups":groups})).is_none());
    }
}
