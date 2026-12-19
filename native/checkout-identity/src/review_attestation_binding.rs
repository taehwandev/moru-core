//! owner: review attestation digest and ledger binding; allowed imports:
//! serde_json and sha2; forbidden imports: filesystem, Git and admission;
//! callers/tests: proposed completion dispatch and inline fixtures;
//! verification: exact digest and ordered ledger mismatch comparisons.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub(crate) fn probe(payload: &Value) -> Option<Value> {
    let canonical = payload.get("canonical")?.as_str()?;
    if canonical.len() > 256 * 1024 || !canonical.is_ascii() {
        return None;
    }
    let record: Value = serde_json::from_str(canonical).ok()?;
    let version = record.get("schema_version")?.as_u64()?;
    if !matches!(version, 1..=3)
        || record.get("status")?.as_str()? != "SUCCESS"
        || record.get("attestation_id").is_some()
    {
        return None;
    }
    let id = payload.get("attestation_id")?.as_str()?;
    let count = record.get("changed_path_count")?.as_u64()?.to_string();
    let mut expected = vec![
        id,
        record.get("review_scope")?.as_str()?,
        record.get("review_paths_fingerprint")?.as_str()?,
        count.as_str(),
    ];
    if version != 1 {
        expected.push(record.get("review_subject_fingerprint")?.as_str()?);
    }
    let ledger = payload.get("ledger")?.as_array()?;
    if ledger.len() != expected.len() {
        return None;
    }
    let mut mismatches = u32::from(id != format!("{:x}", Sha256::digest(canonical.as_bytes())));
    if payload.get("ledger_source")?.as_str()? != "review" {
        mismatches |= 2;
    }
    for (index, (observed, expected)) in ledger.iter().zip(expected).enumerate() {
        if !(observed.is_string() || observed.is_null()) {
            return None;
        }
        if observed.as_str() != Some(expected) {
            mismatches |= 1 << (index + 2);
        }
    }
    let mut result = json!({"mismatches": mismatches});
    if let Some(current) = payload.get("current") {
        let mut stale = 0u8;
        for (index, field) in ["preflight_evidence", "route_fingerprint", "agent_run_id"]
            .iter()
            .enumerate()
        {
            if record.get(*field)? != current.get(*field)? {
                stale |= 1 << index;
            }
        }
        result["stale"] = json!(stale);
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compares_digest_and_ledger_and_declines_unsupported_input() {
        let canonical = r#"{"changed_path_count":1,"review_paths_fingerprint":"paths","review_scope":"working-tree","review_subject_fingerprint":"subject","schema_version":3,"status":"SUCCESS"}"#;
        let id = format!("{:x}", Sha256::digest(canonical.as_bytes()));
        let mut payload = json!({
            "canonical": canonical, "attestation_id": id, "ledger_source": "review",
            "ledger": [id, "working-tree", "paths", "1", "subject"],
        });
        assert_eq!(probe(&payload), Some(json!({"mismatches": 0})));
        payload["canonical"] = json!(canonical.replace("working-tree", "pathspec: tracked"));
        payload["ledger_source"] = json!("manual");
        payload["ledger"][0] = json!("foreign");
        payload["ledger"][3] = Value::Null;
        assert_eq!(probe(&payload), Some(json!({"mismatches": 47})));
        payload["ledger"][3] = json!(1);
        assert_eq!(probe(&payload), None);
        payload["canonical"] = json!("{");
        assert_eq!(probe(&payload), None);
    }
}
