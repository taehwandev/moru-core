//! owner: pending checkout notice classification only.
//! allowed imports: serde_json and std; forbidden imports: Git, files, session state and settlement.
//! callers/tests: completion_process and test_agent_pending_publication_policy_native.
//! verification: rustfmt and focused Python notice tests.

use serde_json::{json, Value};

pub(super) fn classify(payload: &Value) -> Option<Value> {
    let kinds = payload.get("kinds")?.as_array()?;
    let codex = payload.get("codex")?.as_bool()?;
    let v2 = payload.get("v2")?.as_bool()?;
    if payload.as_object()?.len() != 3 || kinds.len() > 256 {
        return None;
    }
    let mut local = v2 && !kinds.is_empty();
    let mut external = codex && !kinds.is_empty();
    for kind in kinds {
        match kind.as_str()? {
            "publication.commit" | "publication.integrate" => external = false,
            "publication.push" | "publication.pull-request" => local = false,
            "" => {
                local = false;
                external = false;
            }
            _ => return None,
        }
    }
    Some(json!({"local": local, "external_hint": external}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mixed_or_unrecognized_debt_never_gets_a_special_notice() {
        let plan = |kinds: Value| classify(&json!({"kinds":kinds,"codex":true,"v2":true}));
        for kinds in [
            json!([]),
            json!(["publication.commit", "publication.push"]),
            json!([""]),
        ] {
            assert_eq!(
                plan(kinds),
                Some(json!({"local":false,"external_hint":false}))
            );
        }
        assert_eq!(
            plan(json!(["publication.integrate"])),
            Some(json!({"local":true,"external_hint":false}))
        );
        assert_eq!(
            plan(json!(["publication.push"])),
            Some(json!({"local":false,"external_hint":true}))
        );
        assert!(plan(json!([true])).is_none());
    }
}
