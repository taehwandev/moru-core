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
    if fields.len() != 2 {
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
    Some(json!({"verdict": skill_curator_recurrence::recurrence(&records, &gaps)?}))
}
