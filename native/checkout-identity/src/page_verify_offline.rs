//! Pure page verification over already captured evidence.
//! The caller supplies Python-compatible truth values and formatted blocker
//! descriptions. Inputs outside the typed boundary use the Python reference.
//! owner: offline verdict projection; allowed imports: serde_json and pure verdict modules;
//! forbidden imports: browser, network, model, subprocess and state I/O;
//! callers/tests: guarded completion probe and test_page_verify_native_callers;
//! verification: typed requests, strict rows envelope, and Python fallback fixtures.

use serde_json::{json, Map, Value};
pub(crate) mod basic;
pub(crate) mod floor;
pub(crate) mod normalize;

type Row = Map<String, Value>;

pub(crate) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    let input = payload.as_object()?;
    let rows = match operation {
        "page-verify-basic-results" if input.len() == 4 => basic::basic_results(
            &read_rows(input.get("items")?)?,
            optional_text(input.get("observer_error")?)?,
            input.get("has_primary_action")?.as_bool()?,
            &read_rows(input.get("failures")?)?,
        )?,
        "page-verify-floor-results" if input.len() == 6 => {
            let blockers = input
                .get("invisible_blockers")?
                .as_array()?
                .iter()
                .map(|value| value.as_str().map(str::to_owned))
                .collect::<Option<Vec<_>>>()?;
            floor::FloorEvidence {
                steps: &read_rows(input.get("steps")?)?,
                first_console_error: optional_text(input.get("first_console_error")?)?,
                invisible_blockers: &blockers,
                has_primary_action: input.get("has_primary_action")?.as_bool()?,
                has_secondary_controls: input.get("has_secondary_controls")?.as_bool()?,
            }
            .floor_results(&read_rows(input.get("items")?)?)?
        }
        "page-verify-normalize-verdicts" if input.len() == 1 => {
            normalize::normalize_verdicts(&read_rows(input.get("settled")?)?)?
        }
        _ => return None,
    };
    Some(json!({"rows": rows}))
}

fn read_rows(value: &Value) -> Option<Vec<Row>> {
    value
        .as_array()?
        .iter()
        .map(|row| row.as_object().cloned())
        .collect()
}

fn optional_text(value: &Value) -> Option<Option<&str>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) => Some(Some(text)),
        _ => None,
    }
}

fn verdict(row: &Row, status: &str, reason: String) -> Row {
    let mut row = row.clone();
    row.insert("verdict".into(), status.into());
    row.insert("reason".into(), reason.into());
    row
}
