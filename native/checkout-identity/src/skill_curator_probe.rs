//! Owner: curator probe DTO. Allowed imports: JSON and the two curator kernels.
//! Forbidden imports: filesystem, admission, subprocesses and state mutation.
//! Callers/tests: CompletionProcess, curator metadata and learning fixtures.
//! Verification: exact DTO fields, slug and timestamp bounds, verdict mapping.
use super::{skill_curator_latest_gaps, skill_curator_recurrence};
use serde_json::{json, Value};

fn safe_slug(value: &str) -> bool {
    (2..=41).contains(&value.len())
        && value.as_bytes()[0].is_ascii_lowercase()
        && value
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_')
}

fn timestamp_shape(value: &str) -> bool {
    let mask = match value.len() {
        0 => return true,
        25 => b"####-##-##T##:##:##+00:00".as_slice(),
        32 => b"####-##-##T##:##:##.######+00:00".as_slice(),
        _ => return false,
    };
    value.bytes().zip(mask).all(|(byte, expected)| {
        if *expected == b'#' {
            byte.is_ascii_digit()
        } else {
            byte == *expected
        }
    })
}

pub(super) fn project(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "skill-curator-latest-gaps" => latest_gaps(payload),
        "skill-curator-recurrence" => recurrence(payload),
        _ => None,
    }
}

fn latest_gaps(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if fields.len() != 1 {
        return None;
    }
    let rows: Vec<(Option<u64>, String, String)> =
        serde_json::from_value(fields.get("rows")?.clone()).ok()?;
    let ordered = rows.iter().any(|(order, _, _)| order.is_some());
    if rows.iter().any(|(order, timestamp, gap)| {
        *order == Some(0)
            || (ordered && !timestamp.is_empty())
            || !timestamp_shape(timestamp)
            || (!gap.is_empty() && !safe_slug(gap))
    }) {
        return None;
    }
    Some(json!({"gaps": skill_curator_latest_gaps::latest_gaps(&rows)}))
}

fn recurrence(payload: &Value) -> Option<Value> {
    let fields = payload.as_object()?;
    if !matches!(fields.len(), 2 | 4) {
        return None;
    }
    let records: Vec<(String, Vec<String>)> =
        serde_json::from_value(fields.get("records")?.clone()).ok()?;
    let gaps: Vec<String> = serde_json::from_value(fields.get("gaps")?.clone()).ok()?;
    if gaps
        .iter()
        .chain(records.iter().flat_map(|(_, gaps)| gaps))
        .any(|gap| !safe_slug(gap))
    {
        return None;
    }
    let verdict = skill_curator_recurrence::recurrence(&records, &gaps)?;
    if fields.len() == 2 {
        return Some(json!({"verdict": verdict}));
    }
    let latest: Vec<String> = serde_json::from_value(fields.get("latest")?.clone()).ok()?;
    let limit = usize::try_from(fields.get("limit")?.as_u64()?).ok()?;
    if latest.iter().any(|gap| !gaps.contains(gap)) {
        return None;
    }
    if verdict != "reopen_single" {
        return Some(json!({"verdict": verdict}));
    }
    let selected = select_gaps(&records.first()?.1, &gaps, &latest, limit);
    Some(json!({"verdict": verdict, "selected": selected}))
}

fn select_gaps<'a>(
    covered: &[String],
    gaps: &'a [String],
    latest: &[String],
    limit: usize,
) -> Vec<&'a str> {
    let mut open: std::collections::BTreeSet<_> = gaps
        .iter()
        .map(String::as_str)
        .filter(|gap| !covered.iter().any(|item| item.as_str() == *gap))
        .collect();
    // A rejected record may name every gap without settling any of them.
    if open.is_empty() {
        open.extend(gaps.iter().map(String::as_str));
    }
    let mut selected = Vec::new();
    for gap in latest {
        if let Some(item) = open.take(gap.as_str()) {
            selected.push(item);
        }
    }
    selected.extend(open);
    let mut rest: std::collections::BTreeSet<_> = gaps.iter().map(String::as_str).collect();
    for &item in &selected {
        rest.remove(item);
    }
    selected.extend(rest);
    selected.truncate(limit);
    selected
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn newest_uncovered_gap_survives_limit_and_rejection() {
        let gaps = ["aa", "bb", "cc", "dd", "ee"].map(String::from);
        assert_eq!(
            select_gaps(&gaps[..3], &gaps, &gaps[4..], 4),
            ["ee", "dd", "aa", "bb"]
        );
        assert_eq!(select_gaps(&gaps, &gaps, &gaps[4..], 2), ["ee", "aa"]);
    }
}
