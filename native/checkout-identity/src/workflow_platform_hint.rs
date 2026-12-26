//! owner: conservative document platform selection from content-free facts.
//! allowed imports: std and serde_json. forbidden imports: environment, filesystem and processes.
//! callers/tests: completion_process, workflow_platform_inference and test_workflow_platform_hint.
//! verification: mixed targets, missing scope, vetoes and malformed inputs.
use serde_json::{json, Value};

const PLATFORMS: [&str; 6] = ["android", "ios", "swift", "kmp", "flutter", "web"];

pub(super) fn select(payload: &Value) -> Option<Value> {
    let mentions = payload.get("mentions")?.as_array()?;
    let scoped = payload.get("scoped")?.as_bool()?;
    let excluded = payload.get("excluded")?.as_bool()?;
    let uncertain = payload.get("uncertain")?.as_bool()?;
    if payload.as_object()?.len() != 4 || mentions.len() > PLATFORMS.len() {
        return None;
    }
    for mention in mentions {
        if !PLATFORMS.contains(&mention.as_str()?) {
            return None;
        }
    }
    let platform = match mentions.as_slice() {
        [only] if scoped && !excluded && !uncertain => only.as_str(),
        _ => None,
    };
    Some(json!({"platform": platform}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_one_scoped_target_and_no_veto() {
        let mut facts = json!({
            "mentions":["swift"], "scoped":true, "excluded":false, "uncertain":false
        });
        assert_eq!(select(&facts), Some(json!({"platform":"swift"})));
        for key in ["scoped", "excluded", "uncertain"] {
            let mut veto = facts.clone();
            veto[key] = json!(key != "scoped");
            assert_eq!(select(&veto), Some(json!({"platform":null})));
            veto[key] = json!(1);
            assert!(select(&veto).is_none());
        }
        facts["mentions"] = json!(["swift", "ios"]);
        assert_eq!(select(&facts), Some(json!({"platform":null})));
        facts["mentions"] = json!(["unknown"]);
        assert!(select(&facts).is_none());
    }
}
