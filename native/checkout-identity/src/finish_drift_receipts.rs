//! Owner: render required-document recovery receipts from observed hashes.
//! Allowed imports: serde_json. Forbidden imports: filesystem, environment and processes.
//! Callers/tests: agent-finish-check and test_agent_finish_admission_native.
//! Verification: exact receipt text for missing snapshots and unreadable documents.
use serde_json::{json, Value};

fn receipt(row: &Value) -> Option<String> {
    let row = row.as_object()?;
    if row.len() != 3 {
        return None;
    }
    let path = row.get("path")?.as_str()?;
    let baseline = match row.get("baseline")? {
        Value::Null => "baseline_sha256 unavailable (no trusted snapshot record for this document; a receipt cannot bind without one)".to_owned(),
        value => format!("baseline_sha256={}", value.as_str()?),
    };
    let prefix = format!("required-doc drift recovery for {path}: {baseline}");
    match row.get("current")? {
        Value::Null => Some(format!("{prefix}; current bytes are unreadable from the rules root, so compute final_sha256 and final_size_bytes from the document itself")),
        current => {
            let fields = current.as_object()?;
            if fields.len() != 2 {
                return None;
            }
            let hash = fields.get("sha256")?.as_str()?;
            let size = fields.get("size_bytes")?.as_u64()?;
            Some(format!("{prefix} final_sha256={hash} final_size_bytes={size}"))
        }
    }
}

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let rows = payload.get("documents")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 512 {
        return None;
    }
    let lines = rows.iter().map(receipt).collect::<Option<Vec<_>>>()?;
    Some(json!({"lines":lines}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distinguishes_zero_bytes_from_unreadable_and_declines_boolean_sizes() {
        let mut row =
            json!({"path":"a","baseline":"old","current":{"sha256":"new","size_bytes":0}});
        assert_eq!(receipt(&row).unwrap(), "required-doc drift recovery for a: baseline_sha256=old final_sha256=new final_size_bytes=0");
        row["current"]["size_bytes"] = json!(false);
        assert_eq!(probe(&json!({"documents":[row]})), None);
        row["current"] = Value::Null;
        row["baseline"] = Value::Null;
        assert!(receipt(&row).unwrap().contains("unavailable (no trusted snapshot record for this document; a receipt cannot bind without one); current bytes are unreadable"));
    }
}
