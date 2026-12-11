//! owner: page verification round outcomes; allowed imports: JSON, collections and pure page verdict helpers;
//! forbidden imports: state, Git, browser, providers or other I/O;
//! callers/tests: verify_project, CLI, AGY stop hook and test_page_verify_output_batches;
//! verification: unchecked items, exit status, disclosure and notice priority.

use crate::page_verify_offline::probe as offline;
use serde_json::{json, Value};
use std::collections::HashMap;

pub(super) fn probe(payload: &Value) -> Option<Value> {
    let mode = payload.get("mode")?.as_str()?;
    match (mode, payload.as_object()?.len()) {
        ("skipped", 5) => skipped(payload),
        ("cli" | "retry" | "final", 2) => {
            let rows = payload.get("rows")?.as_array()?;
            if rows.is_empty() || rows.len() > 1024 {
                return None;
            }
            report(rows, mode)
        }
        _ => None,
    }
}

fn skipped(payload: &Value) -> Option<Value> {
    let items = payload.get("items")?.as_array()?;
    let failures = payload.get("failures")?.as_array()?;
    if items.is_empty() || items.len() > 128 || failures.is_empty() || failures.len() > 512 {
        return None;
    }
    let mut by_id = HashMap::new();
    for failure in failures {
        by_id.insert(failure.get("id")?.as_str()?, failure);
    }
    let mut rows = Vec::with_capacity(items.len());
    let mut bytes = 0;
    for item in items {
        let id = item.get("id")?.as_str()?;
        let row = if let Some(failure) = by_id.get(id) {
            (*failure).clone()
        } else {
            let mut row = item.clone();
            row["verdict"] = json!("fail");
            row["basis"] = json!("unchecked");
            row["reason"] = json!("not checked yet: a basic check failed, fix that first");
            row
        };
        bytes += serde_json::to_vec(&row).ok()?.len();
        if bytes > 400_000 {
            return None;
        }
        rows.push(row);
    }
    let settled = offline(
        "page-verify-settle-input-items",
        &json!({
            "results": rows, "invisible_blockers":payload.get("invisible_blockers")?,
            "probed":payload.get("probed")?,
        }),
    )?;
    offline(
        "page-verify-normalize-verdicts",
        &json!({"settled": settled.get("rows")?}),
    )
}

fn report(rows: &[Value], mode: &str) -> Option<Value> {
    let input = json!({"results":rows});
    let observer = offline("page-verify-observer-error", &input)?;
    let error = observer.get("reason")?.as_str()?;
    if mode != "cli" {
        let response = offline(
            "page-verify-failure-lines",
            &json!({"results":rows,"message":mode}),
        )?;
        let feedback = response.get("text")?.as_str()?;
        if !feedback.is_empty() {
            return Some(json!({"feedback":feedback, "observer":"", "summary":""}));
        }
        if !error.is_empty() {
            return Some(json!({"feedback":"", "observer":error, "summary":""}));
        }
    }
    let mut unverified = Vec::new();
    for row in rows {
        if row["verdict"] == "fail" && row["basis"] == "unverified" {
            unverified.push(json!({
                "id":row.get("id")?, "claim":row.get("claim").cloned().unwrap_or(json!("")),
                "reason":row.get("reason").cloned().unwrap_or(json!("unverified")),
            }));
        }
    }
    let summary = if unverified.is_empty() {
        json!("")
    } else {
        offline(
            "page-verify-unverified-plan",
            &json!({"report_rows":unverified}),
        )?
        .get("text")?
        .clone()
    };
    if mode != "cli" {
        return Some(json!({"feedback":"", "observer":"", "summary":summary}));
    }
    let mut table = Vec::with_capacity(rows.len());
    for row in rows {
        table.push(json!({"id":row.get("id")?, "verdict":row.get("verdict")?, "reason":row.get("reason")?}));
    }
    let rendered = offline("page-verify-result-table", &json!({"rows":table}))?;
    let flags = offline("page-verify-blocking-flags", &input)?;
    let blocked = flags.get("flags")?.as_array()?.contains(&Value::Bool(true));
    let failed = blocked || !error.is_empty() || unverified.len() == rows.len();
    Some(json!({"table":rendered.get("text")?, "summary":summary, "failed":failed}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mixed_reports_distinguish_missing_observer_and_confirmed_failure() {
        let mut rows = json!([
            {"id":"a","verdict":"pass","reason":"seen","claim":"works"},
            {"id":"b","verdict":"fail","basis":"unverified","reason":"missed"}
        ]);
        let cli = |rows: &Value| probe(&json!({"mode":"cli","rows":rows})).unwrap();
        assert_eq!(cli(&rows)["failed"], false);
        assert_eq!(cli(&json!([rows[1]]))["failed"], true);
        rows[1]["reason"] = json!("observer failed: timeout");
        assert_eq!(cli(&rows)["failed"], true);
        let notice = |rows: &Value| probe(&json!({"mode":"retry","rows":rows})).unwrap();
        assert_eq!(notice(&rows)["observer"], "observer failed: timeout");
        rows[0]["verdict"] = json!("fail");
        assert_eq!(notice(&rows)["observer"], "");
        assert!(notice(&rows)["feedback"]
            .as_str()
            .unwrap()
            .contains("works"));
    }

    #[test]
    fn skipped_round_keeps_last_failure_and_settles_input() {
        let result = probe(&json!({"mode":"skipped","items":[{"id":"a"},{"id":"b"},{"id":"input-reaches-controls"}],
            "failures":[{"id":"a","verdict":"fail","reason":"first"},{"id":"a","verdict":"fail","reason":"last"}],
            "probed":true,"invisible_blockers":[]})).unwrap();
        assert_eq!(result["rows"][0]["reason"], "last");
        assert_eq!(result["rows"][1]["basis"], "unchecked");
        assert_eq!(result["rows"][2]["verdict"], "pass");
    }
}
