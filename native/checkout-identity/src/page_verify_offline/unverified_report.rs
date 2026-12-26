//! owner: unverified page report text; allowed imports: serde_json and string formatting;
//! forbidden imports: I/O and provider APIs; callers/tests: verifier and offline caller fixtures;
//! verification: ordered disclosure text and rejection of malformed rows.

use serde_json::{json, Value};
use std::fmt::Write;

const HEADER: &str = "Reported unverified items (not blocking):\n";
const FOOTER: &str =
    "Do not claim these items passed; state them plainly as unverified in your final report.";

pub(super) fn project(input: &super::Row) -> Option<Value> {
    if input.len() != 1 {
        return None;
    }
    render(input.get("report_rows")?.as_array()?)
}

fn render(rows: &[Value]) -> Option<Value> {
    if rows.is_empty() || rows.len() > 4096 {
        return None;
    }
    let mut text = String::from(HEADER);
    let mut referenced = false;
    for (index, row) in rows.iter().enumerate() {
        let row = row.as_object()?;
        if row.len() != 3 {
            return None;
        }
        let id = row.get("id")?.as_str()?;
        let claim = row.get("claim")?.as_str()?;
        let reason = if let Some(slot) = row.get("reason_ref") {
            referenced = true;
            let source = usize::try_from(slot.as_u64()?).ok()?;
            // Only earlier literal rows can be referenced. Never follow chains.
            rows[..index].get(source)?.get("reason")?.as_str()?
        } else {
            row.get("reason")?.as_str()?
        };
        writeln!(text, "- {id}: {claim} ({reason})").ok()?;
        if (referenced || rows.len() > 1024) && text.len() > 400_000 {
            return None;
        }
    }
    text.push_str(FOOTER);
    Some(json!({"text": text}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expands_only_prior_literals_and_bounds_repeated_output() {
        let first = json!({"id":"a","claim":"","reason":"확인"});
        let next = json!({"id":"b","claim":"","reason_ref":0});
        let mut rows = vec![first.clone()];
        rows.extend(vec![next.clone(); 4095]);
        let report = render(&rows).unwrap();
        assert_eq!(
            report["text"].as_str().unwrap().matches("(확인)").count(),
            4096
        );
        rows.push(next.clone());
        assert!(render(&rows).is_none());
        rows.pop();
        rows[0]["reason"] = json!("x".repeat(100));
        assert!(render(&rows).is_none());
        assert!(render(&[next.clone()]).is_none());
        assert!(render(&[first, next, json!({"id":"c","claim":"","reason_ref":1})]).is_none());
    }

    #[test]
    fn reports_unverified_items_in_order_and_keeps_the_disclosure() {
        let rows = json!([
            {"id": "first", "claim": "Moves", "reason": "unverified"},
            {"id": "last", "claim": "", "reason": "Not seen"}
        ]);
        assert_eq!(
            render(rows.as_array().unwrap()),
            Some(json!({"text": concat!(
                "Reported unverified items (not blocking):\n",
                "- first: Moves (unverified)\n",
                "- last:  (Not seen)\n",
                "Do not claim these items passed; state them plainly as unverified in your final report."
            )}))
        );
        assert!(render(&[json!({"id": "bad", "claim": "", "reason": false})]).is_none());
    }
}
