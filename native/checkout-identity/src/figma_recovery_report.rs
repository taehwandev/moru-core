//! owner: Figma recovery diagnostics; allowed imports: serde_json, figma_validation_output;
//! forbidden imports: filesystem, network, subprocesses;
//! callers/tests: completion_process, test_figma_validate_policy_native;
//! verification: offline validation fixtures and rustfmt.
use serde_json::{json, Value};

fn percent(found: u64, total: u64, empty: u128) -> u128 {
    if total == 0 {
        empty
    } else {
        u128::from(found) * 100 / u128::from(total)
    }
}

pub(super) fn render(payload: &Value) -> Option<Value> {
    let mut lines = payload.get("coverage_lines")?.as_array()?.clone();
    let counts = payload.get("recovery")?.as_array()?;
    if payload.as_object()?.len() != 3 || lines.len() != 7 || counts.len() != 5 {
        return None;
    }
    let images = counts[0].as_u64()?;
    let fills = counts[1].as_u64()?;
    let linked = counts[2].as_u64()?;
    let total = counts[3].as_u64()?;
    let chains = counts[4].as_u64()?;
    let image_pct = percent(images, fills, 100);
    let asset_pct = percent(linked, total, 0);
    lines.insert(
        4,
        Value::String(format!(
            "- Image-fill recovery: {images}/{fills} ({image_pct}%)"
        )),
    );
    lines.insert(
        5,
        Value::String(format!(
            "- Overall asset recovery: {linked}/{total} ({asset_pct}%), fallback chains {chains}"
        )),
    );
    let problems = payload.get("problems")?;
    super::figma_validation_output::render(&json!({"problems": problems, "coverage_lines": lines}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recovery_uses_floor_and_distinct_empty_defaults() {
        let mut payload = json!({"problems": [], "coverage_lines": ["a","b","c","d","e","f","g"], "recovery": [0,0,0,0,2]});
        let result = render(&payload).unwrap();
        assert!(result["report"]
            .as_str()
            .unwrap()
            .contains("0/0 (100%)\n- Overall asset recovery: 0/0 (0%), fallback chains 2\ne"));
        assert_eq!(percent(2, 3, 0), 66);
        assert_eq!(percent(u64::MAX, u64::MAX, 0), 100);
        payload["recovery"][0] = json!(false);
        assert!(render(&payload).is_none());
    }
}
