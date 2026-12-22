//! owner: keyword campaign query merging; allowed imports: serde_json and std;
//! forbidden imports: URLs, product text, filesystem, network and providers;
//! callers/tests: marketing_decisions and test_marketing_optimizer;
//! verification: duplicate overwrite order, reserved keys and bounded IDs.
use serde_json::Value;

// 0..4 name the generated source, medium, campaign and term. Other
// references name a decoded input pair by its position plus four.
pub(super) fn merge(keys: &Value) -> Option<Vec<usize>> {
    let keys = keys.as_array()?;
    if keys.len() > 512 {
        return None;
    }
    let mut positions = vec![None; 4];
    let mut order = Vec::new();
    for (index, key) in keys.iter().enumerate() {
        let id = usize::try_from(key.as_u64()?).ok()?;
        if id == positions.len() {
            positions.push(None);
        }
        let slot = positions.get_mut(id)?;
        let value = if id < 4 { id } else { index + 4 };
        if let Some(position) = *slot {
            // Last value wins without changing the first insertion position.
            order[position] = value;
        } else {
            *slot = Some(order.len());
            order.push(value);
        }
    }
    for (key, slot) in positions[..4].iter().enumerate() {
        if slot.is_none() {
            order.push(key);
        }
    }
    Some(order)
}

#[test]
fn campaign_overwrites_in_place_and_appends_missing_fields() {
    use serde_json::json;
    let input = json!({"campaign":[4,3,5,4,0,6,3],"filters":["all","ko"]});
    assert_eq!(
        super::probe("marketing-keyword-templates", &input),
        Some(json!({"selected":[1,3,5,7],"order":[7,3,6,0,9,1,2]}))
    );
    assert_eq!(merge(&json!([])), Some(vec![0, 1, 2, 3]));
    assert_eq!(merge(&json!(vec![4; 512])), Some(vec![515, 0, 1, 2, 3]));
    for invalid in [
        json!([5]),
        json!([4, 6]),
        json!([true]),
        json!(vec![4; 513]),
    ] {
        assert!(merge(&invalid).is_none());
    }
}
