//! Owner: read-only finish evidence phrase group classification. Allowed: serde_json.
//! Forbidden: evidence storage, gate records, or lifecycle authority.
//! Callers/tests: core finish gate validators and test_finish_evidence_native_callers.
//! Verification: preserve ordered missing groups for the supplied phrase table.
use serde_json::{json, Value};

pub(crate) fn missing(payload: &Value, expected_groups: usize) -> Option<Value> {
    let text = payload.get("text")?.as_str()?;
    let groups = payload.get("groups")?.as_array()?;
    if groups.len() != expected_groups || text.is_empty() {
        return None;
    }
    let mut missing = Vec::new();
    for (index, group) in groups.iter().enumerate() {
        let phrases = group.as_array()?;
        if phrases.is_empty() || phrases.len() > 64 {
            return None;
        }
        let mut present = false;
        for phrase in phrases {
            let phrase = phrase.as_str()?;
            if phrase.is_empty() {
                return None;
            }
            present |= text.contains(phrase);
        }
        if !present {
            missing.push(index);
        }
    }
    Some(json!({"missing": missing}))
}
