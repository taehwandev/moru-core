//! owner: funnel advice; allowed imports: std and serde_json; forbidden imports: filesystem, process, network; callers/tests: completion_process and test_marketing_policy_native; verification: focused marketing tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn plan(payload: &Value) -> Option<Value> {
    let keys = payload.get("keys")?.as_array()?;
    if payload.as_object()?.len() != 1 || !(1..=512).contains(&keys.len()) {
        return None;
    }
    let mut advice = Vec::with_capacity(keys.len());
    for key in keys {
        let [stage, percent] = key.as_array()?.as_slice() else {
            return None;
        };
        let p = percent.as_u64()?;
        if p > 100 {
            return None;
        }
        advice.push(match stage.as_u64()? {
            0 => json!(["headline_intent_mismatch", format!("Low landing->engaged (<{p}%): align hero headline with search pain-point and proof.")]),
            1 => json!(["cta_activation_friction", format!("Low engaged->activation (<{p}%): place primary CTA/trial/download above the fold.")]),
            2 => json!(["onboarding_signup_drop", format!("Low activation->account/day-1 (<{p}%): shorten onboarding to one immediate core action.")]),
            3 if p == 0 => json!(["healthy_funnel", "Stage conversion ratios meet archetype benchmarks; scale traffic on winning keywords."]),
            _ => return None,
        });
    }
    Some(json!({"advice": advice}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserves_order_and_declines_invalid_batches() {
        let rows = plan(&json!({"keys":[[3,0],[1,15],[0,20],[2,5]]})).unwrap();
        assert_eq!(rows["advice"][0][0], "healthy_funnel");
        assert_eq!(
            rows["advice"][1][1],
            "Low engaged->activation (<15%): place primary CTA/trial/download above the fold."
        );
        for bad in [
            json!([false, 0]),
            json!([3, 1]),
            json!([0, 101]),
            json!([4, 0]),
        ] {
            assert!(plan(&json!({"keys":[[0,20],bad]})).is_none());
        }
    }
}
