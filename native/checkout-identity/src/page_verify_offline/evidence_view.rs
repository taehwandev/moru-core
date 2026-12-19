//! owner: captured step, timeline and frame selection batch;
//! allowed imports: JSON, collections and pure offline page projections;
//! forbidden imports: browser, filesystem, provider, network and image data;
//! callers/tests: judge_loaded through the guarded completion probe and view_tests;
//! verification: text parity, frame order, sample limits and duplicate-label fallback.

use super::{projection, screenshot_sample, timeline, Row};
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn prepare(input: &Row) -> Option<Value> {
    let steps = input.get("steps")?.as_array()?;
    let samples = input.get("samples")?.as_array()?;
    if input.len()
        != 5 + usize::from(input.contains_key("text_ids"))
            + usize::from(input.contains_key("row_refs"))
        || steps.is_empty()
        || steps.len() > 1024
        || samples.len() > 4096
    {
        return None;
    }
    let compact;
    let sampling = if let Some(ids) = input.get("text_ids") {
        compact = sampling_rows(steps, ids.as_array()?)?;
        compact.as_slice()
    } else {
        steps.as_slice()
    };
    let indices = frames(input, sampling)?;
    let rendered = projection::render("page-verify-step-text", &json!({"rows": steps}))?;
    let text = rendered.get("text")?.as_str()?;
    let timeline = timeline::render(samples)?;
    let changes = timeline.get("text")?.as_str()?;
    Some(json!({"text":format!("{text}\nTIMELINE:\n{changes}"), "indices":indices}))
}

// Distinct complete texts can have identical displayed prefixes.
fn sampling_rows(steps: &[Value], ids: &[Value]) -> Option<Vec<Value>> {
    if ids.len() != steps.len() {
        return None;
    }
    let mut prefixes = vec![""];
    let mut rows = Vec::with_capacity(steps.len());
    for (step, id) in steps.iter().zip(ids) {
        let text = step.get("text")?.as_str()?;
        let index = usize::try_from(id.as_u64()?).ok()?;
        if text.is_empty() != (index == 0) || text.chars().count() > 400 {
            return None;
        }
        if index == prefixes.len() {
            prefixes.push(text);
        } else if *prefixes.get(index)? != text {
            return None;
        }
        let token = if index == 0 {
            String::new()
        } else {
            index.to_string()
        };
        rows.push(json!({"label":step.get("label")?.as_str()?, "text":token}));
    }
    Some(rows)
}

fn frames(input: &Row, steps: &[Value]) -> Option<Vec<usize>> {
    let limit = input.get("limit")?.as_u64()?;
    let late_limit = input.get("late_limit")?.as_u64()?;
    if !(1..=1024).contains(&limit) || !(2..=64).contains(&late_limit) {
        return None;
    }
    let images = input.get("include_images")?.as_bool()?;
    if input.contains_key("row_refs") && (!images || steps.len() <= limit as usize) {
        return None;
    }
    if !images {
        return Some(Vec::new());
    }
    if steps.len() <= limit as usize {
        return Some((0..steps.len()).collect());
    }
    // Distinct text proves same-label rows unequal. Matching pairs still need
    // the full Python rows, since image paths and other fields are omitted.
    let references = if let Some(raw) = input.get("row_refs") {
        let refs: Vec<usize> = serde_json::from_value(raw.clone()).ok()?;
        if refs.len() != steps.len() {
            return None;
        }
        for (i, &first) in refs.iter().enumerate() {
            if first > i
                || refs[first] != first
                || steps[first]["label"] != steps[i]["label"]
                || steps[first]["text"] != steps[i]["text"]
            {
                return None;
            }
        }
        Some(refs)
    } else {
        let mut identities = HashSet::new();
        for step in steps {
            if !identities.insert((step.get("label")?.as_str()?, step.get("text")?.as_str()?)) {
                return None;
            }
        }
        None
    };
    let request = json!({"steps": steps, "limit": limit, "late_limit": late_limit});
    let mut selected = screenshot_sample::sample(request.as_object()?)?;
    let mut indices: Vec<usize> =
        serde_json::from_value(selected.get_mut("indices")?.take()).ok()?;
    if let Some(refs) = references {
        let chosen: HashSet<_> = indices.iter().map(|&i| refs[i]).collect();
        return Some(
            (0..steps.len())
                .filter(|&i| chosen.contains(&refs[i]))
                .take(limit as usize)
                .collect(),
        );
    }
    indices.sort_unstable();
    indices.truncate(limit as usize);
    Some(indices)
}
