//! owner: stable sample ordering for overhead report percentiles;
//! allowed imports: serde_json; forbidden imports: filesystem, process execution and environment;
//! callers/tests: moru_overhead_report, test_moru_overhead_report_policy_native;
//! verification: focused overhead report tests and rustfmt.

use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    let samples = fields.get("samples")?.as_array()?;
    if fields.len() != 1 || !(128..=4096).contains(&samples.len()) {
        return None;
    }
    let mut values = Vec::with_capacity(samples.len());
    for sample in samples {
        let value = sample.as_f64()?;
        if !value.is_finite() || value.abs() > 9_007_199_254_740_992.0 {
            return None;
        }
        values.push(value);
    }
    let mut indices: Vec<_> = (0..values.len()).collect();
    // Stable numeric comparison keeps signed zeros in input order.
    indices.sort_by(|&a, &b| values[a].partial_cmp(&values[b]).unwrap());
    Some(json!({"indices": indices}))
}
