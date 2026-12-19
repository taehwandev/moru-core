//! owner: screen and code verdict reconciliation; allowed imports: order and verdict rows;
//! forbidden imports: citation acquisition, browser, provider and filesystem access;
//! callers/tests: verify_judging.combine and the offline page-verifier caller fixtures;
//! verification: verdict precedence, reason order, character limits and exact fallback.

use super::{verdict, Row};
use std::cmp::Ordering;

pub(super) fn merge(results: &[Row], code: &Row) -> Option<Vec<Row>> {
    results
        .iter()
        .map(|row| {
            let id = row.get("id")?.as_str()?;
            let Some(code_row) = code.get(id).filter(|value| !value.is_null()) else {
                return Some(row.clone());
            };
            let visual = row.get("verdict")?.as_str()?;
            let by_code = code_row.get("verdict")?.as_str()?;
            let visual_reason = row.get("reason")?.as_str()?;
            let code_reason = code_row.get("reason")?.as_str()?;
            let citation = code_row.get("evidence")?.as_str()?;
            let order = rank(visual)?.cmp(&rank(by_code)?);
            let status = if order == Ordering::Less {
                by_code
            } else {
                visual
            };
            let parts = match order {
                Ordering::Greater => ["screens: ", visual_reason, "", "", "", "", ""],
                Ordering::Less => ["", "", "code: ", code_reason, " [", citation, "]"],
                Ordering::Equal => [
                    "screens: ",
                    visual_reason,
                    " | code: ",
                    code_reason,
                    " [",
                    citation,
                    "]",
                ],
            };
            let reason = parts
                .iter()
                .flat_map(|part| part.chars())
                .take(600)
                .collect();
            Some(verdict(row, status, reason))
        })
        .collect()
}

fn rank(status: &str) -> Option<u8> {
    match status {
        "unobserved" => Some(0),
        "pass" => Some(1),
        "fail" => Some(2),
        _ => None,
    }
}
