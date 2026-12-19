use super::{verdict, Row};

/// Apply after Python's settle_input_items. A non-string reason on an
/// unobserved row needs Python's formatting and is declined here.
pub(crate) fn normalize_verdicts(settled: &[Row]) -> Option<Vec<Row>> {
    settled
        .iter()
        .map(|row| {
            let mut result = row.clone();
            match row.get("verdict")?.as_str() {
                Some("unobserved") => {
                    let reason = "unverified: "
                        .chars()
                        .chain(row.get("reason")?.as_str()?.chars())
                        .take(400)
                        .collect();
                    result = verdict(row, "fail", reason);
                    result.insert("basis".into(), "unverified".into());
                }
                Some("fail") => {
                    result
                        .entry("basis")
                        .or_insert_with(|| "contradicted".into());
                }
                _ => {}
            }
            Some(result)
        })
        .collect()
}
