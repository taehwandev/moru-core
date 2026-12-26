//! owner: validation section selection, status and success summary.
//! allowed imports: serde_json and std. forbidden imports: filesystem, process and environment.
//! callers/tests: completion_process and test_workflow_validation_report.
//! verification: exact report parity and malformed count controls.
use serde_json::{json, Value};

const HEADERS: [&str; 8] = [
    "Missing workflow references:",
    "Invalid markdown frontmatter:",
    "Broken markdown links:",
    "Invalid workflow route contracts:",
    "Invalid workflow document surface rules:",
    "Invalid strict card anatomy:",
    "Removed workflow CLI options in Markdown:",
    "Invalid guidance nodes or frontmatter relations:",
];

pub(super) fn report(payload: &Value) -> Option<Value> {
    let counts = payload.get("counts")?.as_array()?;
    let failures = payload.get("failures")?.as_array()?;
    if payload.as_object()?.len() != 2 || counts.len() != 3 || failures.len() != HEADERS.len() {
        return None;
    }
    let refs = counts[0].as_u64()?;
    let docs = counts[1].as_u64()?;
    let routes = counts[2].as_u64()?;
    let mut headers = Vec::new();
    for (count, header) in failures.iter().zip(HEADERS) {
        if count.as_u64()? > 0 {
            headers.push(header);
        }
    }
    if headers.is_empty() {
        let summary = format!(
            "OK: {refs} workflow references exist; {docs} markdown frontmatter blocks and links are valid; {routes} route contracts are valid."
        );
        Some(json!({"status": 0, "headers": [], "summary": summary}))
    } else {
        Some(json!({"status": 1, "headers": headers, "summary": ""}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_sections_in_order_and_rejects_invalid_counts() {
        let mut input = json!({"counts":[1,2,3], "failures":[0,0,0,0,0,0,0,0]});
        assert_eq!(report(&input).unwrap()["summary"], "OK: 1 workflow references exist; 2 markdown frontmatter blocks and links are valid; 3 route contracts are valid.");
        input["failures"] = json!([0, 2, 0, 0, 0, 0, 0, 1]);
        assert_eq!(
            report(&input),
            Some(json!({"status":1,"headers":[HEADERS[1], HEADERS[7]],"summary":""}))
        );
        for invalid in [json!(true), json!(-1), json!(1.0)] {
            input["failures"][0] = invalid;
            assert!(report(&input).is_none());
        }
    }
}
