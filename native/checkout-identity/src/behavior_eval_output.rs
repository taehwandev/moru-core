//! owner: offline behavior evaluation CLI output; allowed imports: std and serde_json;
//! forbidden imports: filesystem, process, provider and environment;
//! callers/tests: completion_process and test_agent_behavior_eval_policy_native;
//! verification: focused report parity tests and rustfmt.
use serde_json::{json, Value};

pub(super) fn render(payload: &Value) -> Option<Value> {
    let rows = payload.get("results")?.as_array()?;
    if payload.as_object()?.len() != 1 || rows.len() > 512 {
        return None;
    }
    let mut results = Vec::with_capacity(rows.len());
    let mut passed = 0;
    for row in rows {
        let ok = row.get("passed")?.as_bool()?;
        let failures = row.get("failures")?.as_array()?;
        if row.as_object()?.len() != 4
            || failures.iter().any(|v| !v.is_string())
            || ok != failures.is_empty()
        {
            return None;
        }
        passed += usize::from(ok);
        // Rebuild in CLI order even when transport keys were sorted.
        results.push(json!({
            "provider": row.get("provider")?.as_str()?,
            "case_id": row.get("case_id")?.as_str()?,
            "passed": ok,
            "failures": failures
        }));
    }
    let total = results.len();
    let failed = total - passed;
    let report = json!({"total":total,"passed":passed,"failed":failed,"results":results});
    let mut text = serde_json::to_string_pretty(&report).ok()?;
    // Python escapes non-ASCII and DEL with ensure_ascii=True.
    if !text.is_ascii() || text.contains('\x7f') {
        return None;
    }
    text.push('\n');
    Some(json!({"text":text,"exit_code": i32::from(total == 0 || failed != 0)}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_report_is_unsuccessful() {
        let output = render(&json!({"results":[]})).unwrap();
        assert_eq!(output["exit_code"], 1);
        assert_eq!(
            output["text"],
            "{\n  \"total\": 0,\n  \"passed\": 0,\n  \"failed\": 0,\n  \"results\": []\n}\n"
        );
    }
}
