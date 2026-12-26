//! owner: archive discard disposition after path and receipt checks;
//! allowed imports: serde_json; forbidden imports: filesystem, process and owner lookup;
//! callers/tests: completion_process and test_agent_retire_archives_policy_native;
//! verification: focused discard policy tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 3 {
        return None;
    }
    let all = payload.get("all")?.as_bool()?;
    let approved = payload.get("approved")?.as_bool()?;
    let named = payload.get("named")?.as_bool()?;
    let (proof, kept) = match (all, approved, named) {
        (true, true, _) => ("owner approved discard-all", ""),
        (true, false, _) => ("", "discard-all requires owner approval"),
        (false, true, _) | (false, false, true) => ("owner named discard", ""),
        (false, false, false) => ("", "no owner message names this item"),
    };
    Some(json!({"proof": proof, "kept": kept}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn named_item_cannot_authorize_all() {
        let mut data = json!({"all":true,"approved":false,"named":true});
        assert_eq!(
            classify(&data),
            Some(json!({"proof":"","kept":"discard-all requires owner approval"}))
        );
        data["approved"] = json!(1);
        assert_eq!(classify(&data), None);
    }
}
