//! owner: threshold follow-up prose contradiction checks.
//! allowed imports: bounded JSON and prepared ASCII prose.
//! forbidden imports: filesystem, Git, network and workflow decisions.
//! callers/tests: workflow_validate.py and workflow validator transport cases.
//! verification: scoped exceptions and first matching phrase in policy order.
use serde_json::{json, Value};

const BELOW_THRESHOLD: [&str; 4] = [
    "first observation",
    "first skill observation",
    "below the threshold",
    "below the recurrence threshold",
];
const NON_BLOCKING: [&str; 4] = [
    "must not change finish status",
    "never changes finish",
    "never changes a successful finish",
    "does not change finish status",
];

pub(crate) fn validate(input: &Value) -> Option<Value> {
    let texts = input.get("texts")?.as_array()?;
    if input.as_object()?.len() != 1 || texts.len() > 128 {
        return None;
    }
    let phrases = texts
        .iter()
        .map(|text| {
            let text = text.as_str()?;
            if !text.is_ascii() || text.len() > 4096 {
                return None;
            }
            let text = text.to_ascii_lowercase();
            let phrase = if BELOW_THRESHOLD.iter().any(|marker| text.contains(*marker)) {
                None
            } else {
                NON_BLOCKING.iter().position(|term| text.contains(*term))
            };
            Some(phrase)
        })
        .collect::<Option<Vec<_>>>()?;
    Some(json!({"phrases": phrases}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_first_policy_phrase_and_respects_below_threshold_exception() {
        assert_eq!(
            validate(&json!({"texts": [
                "Never changes finish; must not change finish status",
                "First observation never changes finish",
                "At the threshold it never changes a successful finish"
            ]})),
            Some(json!({"phrases": [0, null, 2]}))
        );
        assert!(validate(&json!({"texts": ["café"]})).is_none());
    }
}
