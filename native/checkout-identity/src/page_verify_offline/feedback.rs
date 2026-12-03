//! owner: offline page failure line projection; allowed imports: typed JSON;
//! forbidden imports: rendering effects, browser, providers and local state;
//! callers/tests: feedback_text and remaining_text through failing_lines;
//! verification: distinct contradicted, unverified and unchecked output.

use serde_json::{json, Value};

pub(super) fn lines(results: &[Value]) -> Option<Value> {
    let mut lines = Vec::new();
    let mut unchecked = Vec::new();
    for result in results {
        let row = result.as_object()?;
        if row.get("verdict")?.as_str()? != "fail" {
            continue;
        }
        let id = row.get("id")?.as_str()?;
        let basis = row.get("basis").and_then(Value::as_str);
        if basis == Some("unchecked") {
            unchecked.push(id);
            continue;
        }
        let claim = row.get("claim")?.as_str()?;
        let reason = row.get("reason")?.as_str()?;
        lines.push(if basis == Some("unverified") {
            format!("- {id}: {claim} Could not be confirmed ({reason}); report this as unverified rather than claiming it passed.")
        } else {
            format!("- {id}: {claim} Observed: {reason}")
        });
    }
    Some(json!({"lines": lines, "unchecked": unchecked}))
}
