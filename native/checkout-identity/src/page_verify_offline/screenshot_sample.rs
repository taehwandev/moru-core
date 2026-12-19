//! owner: bounded screenshot sample indices; allowed imports: typed JSON and arithmetic;
//! forbidden imports: browser, provider, filesystem, network and image bytes;
//! callers/tests: select_steps and the offline page verifier caller fixtures;
//! verification: required frames, control budget, late deduplication and ties-to-even sampling.

use super::Row;
use serde_json::{json, Value};

pub(super) fn sample(input: &Row) -> Option<Value> {
    if input.len() != 3 {
        return None;
    }
    let steps = input.get("steps")?.as_array()?;
    let limit = input.get("limit")?.as_u64()?;
    let late_limit = input.get("late_limit")?.as_u64()?;
    if steps.len() > 1024 || !(1..=1024).contains(&limit) || !(2..=64).contains(&late_limit) {
        return None;
    }
    let mut keep = Vec::new();
    let mut controls = Vec::new();
    let mut late = Vec::new();
    let mut previous_late_text = "";
    let mut labels = std::collections::HashSet::new();
    for (index, step) in steps.iter().enumerate() {
        let label = step.get("label")?.as_str()?;
        labels.insert(label);
        if label == "initial"
            || ["default-view", "pointer-", "mobile-"]
                .iter()
                .any(|prefix| label.starts_with(*prefix))
        {
            keep.push(index);
        } else if label.starts_with("control-") {
            controls.push(index);
        } else if label.starts_with("late-") {
            let text = match step.get("text") {
                None | Some(Value::Null) => "",
                Some(value) => value.as_str()?,
            };
            if text.is_empty() || text != previous_late_text {
                late.push(index);
                previous_late_text = text;
            }
        }
    }
    let late_limit = late_limit as usize;
    let control_limit = (limit as usize).saturating_sub(keep.len() + late_limit);
    keep.extend(controls.into_iter().take(control_limit));
    if late.len() <= late_limit {
        keep.extend(late);
    } else {
        let denominator = late_limit - 1;
        keep.extend(
            (0..late_limit).map(|slot| late[round_half_even(slot * (late.len() - 1), denominator)]),
        );
    }
    keep.sort_unstable();
    // Duplicate labels need whole-row equality against the original Python rows.
    if labels.len() == steps.len() {
        keep.truncate(limit as usize);
    }
    Some(json!({"indices": keep}))
}

fn round_half_even(numerator: usize, denominator: usize) -> usize {
    let quotient = numerator / denominator;
    let twice_remainder = 2 * (numerator % denominator);
    let round_up =
        twice_remainder > denominator || (twice_remainder == denominator && quotient % 2 == 1);
    quotient + round_up as usize
}
