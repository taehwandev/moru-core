//! owner: workflow documentation reading budget.
//! allowed imports: bounded JSON and in-memory strings and sizes.
//! forbidden imports: filesystem, Git, network, and workflow mutation.
//! callers/tests: workflow_validate.py and test_workflow_validate.py.
//! verification: ordered diagnostics, threshold boundary, and Python fallback.
use serde_json::{json, Value};

pub(crate) fn reading_budget(input: &Value) -> Option<Value> {
    let sizes = input.get("sizes")?.as_array()?;
    if input.as_object()?.len() != 1 || sizes.len() > 1024 {
        return None;
    }
    let sizes = sizes
        .iter()
        .map(|size| u32::try_from(size.as_u64()?).ok())
        .collect::<Option<Vec<_>>>()?;
    let total: u64 = sizes.iter().map(|size| u64::from(*size)).sum();
    let mut order = Vec::new();
    if total >= 100_000 {
        order.extend(0..sizes.len());
        order.sort_by_key(|index| std::cmp::Reverse(sizes[*index]));
    }
    Some(json!({"total": total, "order": order}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_sizes_and_extra_fields() {
        for input in [
            json!({"sizes": [-1]}),
            json!({"sizes": [false]}),
            json!({"sizes": [4294967296_u64]}),
            json!({"sizes": vec![0; 1025]}),
            json!({"sizes": [], "extra": 0}),
        ] {
            assert!(reading_budget(&input).is_none());
        }
    }
}
