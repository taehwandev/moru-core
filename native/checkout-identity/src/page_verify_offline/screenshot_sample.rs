//! owner: bounded screenshot sample indices; allowed imports: typed JSON and arithmetic;
//! forbidden imports: browser, provider, filesystem, network and image bytes;
//! callers/tests: select_steps and the offline page verifier caller fixtures;
//! verification: required frames, control budget, late deduplication and ties-to-even sampling.

use super::Row;
use serde_json::{json, Value};

pub(super) fn sample(input: &Row) -> Option<Value> {
    let refs = input.get("row_refs");
    if input.len() != 3 + usize::from(refs.is_some()) {
        return None;
    }
    let compact = input.contains_key("frames");
    let steps = input
        .get(if compact { "frames" } else { "steps" })?
        .as_array()?;
    let limit = input.get("limit")?.as_u64()?;
    let late_limit = input.get("late_limit")?.as_u64()?;
    if steps.len() > 4096
        || (!compact && (steps.len() > 1024 || refs.is_some()))
        || !(1..=1024).contains(&limit)
        || !(2..=64).contains(&late_limit)
    {
        return None;
    }
    let mut keep = Vec::new();
    let mut controls = Vec::new();
    let mut late = Vec::new();
    let mut previous_late_text = None;
    let mut next_id = 1;
    let mut labels = std::collections::HashSet::new();
    for (index, step) in steps.iter().enumerate() {
        let (label, identity) = if compact {
            let [label, id] = step.as_array()?.as_slice() else {
                return None;
            };
            let number = id.as_u64()?;
            if number > next_id {
                return None;
            }
            if number == next_id {
                next_id += 1;
            }
            (label.as_str()?, (number != 0).then_some(id))
        } else {
            let label = step.get("label")?.as_str()?;
            let identity = match step.get("text") {
                None | Some(Value::Null) => None,
                Some(value) => (!value.as_str()?.is_empty()).then_some(value),
            };
            (label, identity)
        };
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
            if identity.is_none() || identity != previous_late_text {
                late.push(index);
                previous_late_text = identity;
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
    if let Some(raw) = refs {
        let refs: Vec<usize> = serde_json::from_value(raw.clone()).ok()?;
        if refs.len() != steps.len() {
            return None;
        }
        for (i, &first) in refs.iter().enumerate() {
            if first > i || refs[first] != first || steps[first] != steps[i] {
                return None;
            }
        }
        let chosen: std::collections::HashSet<_> = keep.into_iter().map(|i| refs[i]).collect();
        let selected: Vec<_> = (0..steps.len())
            .filter(|&i| chosen.contains(&refs[i]))
            .take(limit as usize)
            .collect();
        return Some(json!({"selected":selected}));
    }
    // Duplicate labels need whole-row equality against the original Python rows.
    if labels.len() == steps.len() {
        keep.truncate(limit as usize);
    }
    Some(json!({"indices": keep}))
}

#[test]
fn compact_duplicates_expand_before_the_limit() {
    let mut request = json!({"frames":vec![json!(["late-a",1]);4096],
        "row_refs":vec![0;4096],"limit":2,"late_limit":5});
    assert_eq!(
        sample(request.as_object().unwrap()),
        Some(json!({"selected":[0,1]}))
    );
    request["row_refs"][1] = json!(2);
    assert!(sample(request.as_object().unwrap()).is_none());
    request["row_refs"][1] = json!(0);
    request["frames"][1][0] = json!("initial");
    assert!(sample(request.as_object().unwrap()).is_none());
}

#[test]
fn compact_frames_keep_empty_text_and_reject_identity_gaps() {
    let mut request = json!({"frames":[["late-a",1],["late-b",1],["late-c",0],
        ["late-d",0],["late-e",1]],"limit":4,"late_limit":5});
    assert_eq!(
        sample(request.as_object().unwrap()),
        Some(json!({"indices":[0,2,3,4]}))
    );
    for invalid in [json!(2), json!(true), json!(-1)] {
        request["frames"][0][1] = invalid;
        assert_eq!(sample(request.as_object().unwrap()), None);
    }
}

fn round_half_even(numerator: usize, denominator: usize) -> usize {
    let quotient = numerator / denominator;
    let twice_remainder = 2 * (numerator % denominator);
    let round_up =
        twice_remainder > denominator || (twice_remainder == denominator && quotient % 2 == 1);
    quotient + round_up as usize
}
