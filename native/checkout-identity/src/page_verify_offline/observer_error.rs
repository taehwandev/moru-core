//! owner: offline observer failure recognition; allowed imports: typed JSON;
//! forbidden imports: browser, provider, subprocess, filesystem and network I/O;
//! callers/tests: combined page output reporting;
//! verification: first unverified observer failure wins, with Python fallback for other types.

use serde_json::Value;

pub(super) fn probe(input: &super::Row) -> Option<Value> {
    let detail = reason(input.get("results")?.as_array()?)?;
    Some(serde_json::json!({"reason":detail}))
}

fn reason(results: &[Value]) -> Option<&str> {
    for result in results {
        let row = result.as_object()?;
        if row.get("verdict").and_then(Value::as_str) != Some("fail")
            || row.get("basis").and_then(Value::as_str) != Some("unverified")
        {
            continue;
        }
        if let Some(value) = row.get("reason").filter(|value| !value.is_null()) {
            let reason = value.as_str()?;
            if reason.contains("observer failed:") {
                return Some(reason);
            }
        }
    }
    Some("")
}
