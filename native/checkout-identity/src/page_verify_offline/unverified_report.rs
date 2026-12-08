//! owner: unverified page report text; allowed imports: serde_json and string formatting;
//! forbidden imports: I/O and provider APIs; callers/tests: verifier and offline caller fixtures;
//! verification: ordered disclosure text and rejection of malformed rows.

use serde_json::{json, Value};
use std::fmt::Write;

pub(super) fn render(rows: &[Value]) -> Option<Value> {
    if rows.is_empty() || rows.len() > 1024 {
        return None;
    }
    let mut text = String::from("Reported unverified items (not blocking):\n");
    for row in rows {
        let row = row.as_object()?;
        if row.len() != 3 {
            return None;
        }
        let id = row.get("id")?.as_str()?;
        let claim = row.get("claim")?.as_str()?;
        let reason = row.get("reason")?.as_str()?;
        writeln!(text, "- {id}: {claim} ({reason})").ok()?;
    }
    text.push_str(
        "Do not claim these items passed; state them plainly as unverified in your final report.",
    );
    Some(json!({"text": text}))
}

#[cfg(test)]
mod tests {
    use super::*;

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
