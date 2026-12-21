//! Pure page verification over already captured evidence.
//! The caller supplies Python-compatible truth values and formatted blocker
//! descriptions. Inputs outside the typed boundary use the Python reference.
//! owner: offline verdict projection; allowed imports: serde_json, collections and pure verdict modules;
//! forbidden imports: browser, network, model, subprocess and state I/O;
//! callers/tests: guarded completion probe and test_page_verify_native_callers;
//! verification: typed requests, strict rows envelope, and Python fallback fixtures.

use serde_json::{json, Map, Value};
mod answer_text;
pub(crate) mod basic;
mod blocking;
mod checklist;
pub(crate) use answer_text::AnswerSource;
pub(crate) use checklist::DerivedItems;
mod citation;
mod code_citation;
mod combine;
mod effect_summary;
mod evidence_view;
mod feedback;
pub(crate) mod floor;
mod input_reach;
mod menu_coverage;
pub(crate) mod normalize;
mod observer_error;
mod pointer_occlusion;
mod projection;
mod screenshot_sample;
mod timeline;
mod unverified_plan;
mod unverified_report;

#[cfg(test)]
mod tests;
#[cfg(test)]
mod view_tests;

type Row = Map<String, Value>;

pub(crate) fn probe(operation: &str, payload: &Value) -> Option<Value> {
    let input = payload.as_object()?;
    let rows = match operation {
        "page-verify-effect-summary" if input.len() == 1 => {
            return effect_summary::summarize(input.get("rows")?.as_array()?);
        }
        "page-verify-source-packet" | "page-verify-step-text" | "page-verify-result-table" => {
            return projection::render(operation, payload);
        }
        "page-verify-screenshot-sample" => return screenshot_sample::sample(input),
        "page-verify-evidence-view" => return evidence_view::prepare(input),
        "page-verify-failure-lines" => {
            let message = match (input.len(), input.get("message")) {
                (1, None) => None,
                (2, Some(mode)) => Some(mode.as_str()?),
                _ => return None,
            };
            return feedback::lines(input.get("results")?.as_array()?, message);
        }
        "page-verify-unverified-plan" if input.len() == 1 => {
            if let Some(rows) = input.get("report_rows") {
                return unverified_report::render(rows.as_array()?);
            }
            return unverified_plan::plan(input.get("rows")?.as_array()?);
        }
        "page-verify-menu-coverage" => return menu_coverage::flags(input),
        "page-verify-pointer-occlusion" if input.len() == 1 => {
            return pointer_occlusion::indices(input.get("groups")?.as_array()?);
        }
        "page-verify-timeline-text" if input.len() == 1 => {
            return timeline::render(input.get("samples")?.as_array()?);
        }
        "page-verify-code-citation-flags" if input.len() == 1 => {
            return Some(
                json!({"flags": code_citation::flags(input.get("citations")?.as_array()?)?}),
            );
        }
        "page-verify-checklist-items" if input.len() == 1 => {
            DerivedItems::clean(input.get("items")?.as_array()?)?
        }
        "page-verify-observer-error" if input.len() == 1 => {
            return observer_error::probe(input);
        }
        "page-verify-basic-results" if input.len() == 4 => basic::basic_results(
            &read_rows(input.get("items")?)?,
            optional_text(input.get("observer_error")?)?,
            input.get("has_primary_action")?.as_bool()?,
            &read_rows(input.get("failures")?)?,
        )?,
        "page-verify-floor-results" if input.len() == 6 => floor_check(input, false)?,
        "page-verify-basic-round" if input.len() == 8 => floor_check(input, true)?,
        "page-verify-normalize-verdicts" if input.len() == 1 => {
            normalize::normalize_verdicts(&read_rows(input.get("settled")?)?)?
        }
        "page-verify-settle-input-items" if input.len() == 3 => input_reach::settle(
            &read_rows(input.get("results")?)?,
            &read_strings(input.get("invisible_blockers")?)?,
            input.get("probed")?.as_bool()?,
        )?,
        "page-verify-combine-verdicts" if input.len() == 2 => combine::merge(
            &read_rows(input.get("results")?)?,
            input.get("code")?.as_object()?,
        )?,
        "page-verify-citation-flags" if input.len() == 3 => {
            return Some(json!({"flags": citation::flags(
                &read_strings(input.get("labels")?)?,
                input.get("has_timeline")?.as_bool()?,
                input.get("citations")?.as_array()?,
            )?}));
        }
        "page-verify-blocking-flags" if input.len() == 1 => {
            return Some(json!({"flags": blocking::flags(input.get("results")?.as_array()?)?}));
        }
        _ => return None,
    };
    Some(json!({"rows": rows}))
}

// A round without a judge can settle every verdict from the same evidence.
fn floor_check(input: &Row, complete_round: bool) -> Option<Vec<Row>> {
    let items = read_rows(input.get("items")?)?;
    let blockers = read_strings(input.get("invisible_blockers")?)?;
    let steps = read_rows(input.get("steps")?)?;
    let primary = input.get("has_primary_action")?.as_bool()?;
    if complete_round {
        if !(1..=128).contains(&items.len()) || steps.len() > 4096 {
            return None;
        }
        // Duplicate IDs need the original rows to preserve last-failure metadata.
        let mut seen = std::collections::HashSet::new();
        for item in &items {
            if item.len() != 1 || !seen.insert(item.get("id")?.as_str()?) {
                return None;
            }
        }
    }
    let failures = floor::FloorEvidence {
        steps: &steps,
        first_console_error: optional_text(input.get("first_console_error")?)?,
        invisible_blockers: &blockers,
        has_primary_action: primary,
        has_secondary_controls: input.get("has_secondary_controls")?.as_bool()?,
    }
    .floor_results(&items)?;
    if !complete_round {
        return Some(failures);
    }
    let error = optional_text(input.get("observer_error")?)?;
    if error.is_some_and(|text| text.len() > 4096) {
        return None;
    }
    let basic = basic::basic_results(&items, error, primary, &failures)?;
    let settled = input_reach::settle(&basic, &blockers, input.get("probed")?.as_bool()?)?;
    normalize::normalize_verdicts(&settled)
}

fn read_rows(value: &Value) -> Option<Vec<Row>> {
    value
        .as_array()?
        .iter()
        .map(|row| row.as_object().cloned())
        .collect()
}

fn read_strings(value: &Value) -> Option<Vec<String>> {
    value
        .as_array()?
        .iter()
        .map(|item| item.as_str().map(str::to_owned))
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
