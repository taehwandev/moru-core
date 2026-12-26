//! owner: protected checkout read-only start exception; allowed imports: serde_json;
//! forbidden imports: filesystem, environment, subprocesses;
//! callers/tests: completion_process and test_claude_pretool_gate_policy_native;
//! verification: rustfmt and mocked workflow start tests.
use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    if payload.as_object()?.len() != 4 {
        return None;
    }
    let routes = payload.get("routes")?.as_u64()?;
    let explicit = payload.get("explicit")?.as_bool()?;
    let read_floor = payload.get("read_floor")?.as_bool()?;
    let mut read_only = routes == 1 && (explicit || read_floor);
    for effect in payload.get("read_effects")?.as_array()? {
        read_only &= effect.as_bool()?;
    }
    Some(json!({"read_only": read_only}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_claim_cannot_override_effect_or_ambiguous_route() {
        let mut p =
            json!({"routes":1,"explicit":true,"read_floor":false,"read_effects":[true,false]});
        assert_eq!(classify(&p), Some(json!({"read_only":false})));
        p["read_effects"] = json!([]);
        assert_eq!(classify(&p), Some(json!({"read_only":true})));
        p["routes"] = json!(2);
        assert_eq!(classify(&p), Some(json!({"read_only":false})));
        p["read_effects"] = json!([1]);
        assert!(classify(&p).is_none());
    }
}
