//! owner: captured step, timeline and frame selection batch;
//! allowed imports: JSON, collections and pure offline page projections;
//! forbidden imports: browser, filesystem, provider, network and image data;
//! callers/tests: judge_loaded through the guarded completion probe and view_tests;
//! verification: text parity, frame order, sample limits and duplicate-label fallback.

use super::{projection, screenshot_sample, timeline, Row};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(super) fn prepare(input: &Row) -> Option<Value> {
    let steps = input.get("steps")?.as_array()?;
    let samples = input.get("samples")?.as_array()?;
    if input.len()
        != 5 + usize::from(input.contains_key("text_ids"))
            + usize::from(input.contains_key("row_refs"))
        || steps.is_empty()
        || steps.len() > 4096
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
    if let Some(positions) = timeline.get("indices") {
        return Some(json!({"text":text, "indices":indices, "timeline":positions}));
    }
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
        let text = match step.get("text")? {
            Value::String(s) => s.as_str(),
            Value::Object(reference) if reference.len() == 1 => {
                let source = usize::try_from(reference.get("excerpt")?.as_u64()?).ok()?;
                steps[..rows.len()].get(source)?.get("text")?.as_str()?
            }
            _ => return None,
        };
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
    let refs = input.get("row_refs");
    let mut identities = HashSet::new();
    let mut texts = HashMap::from([("", 0usize)]);
    let mut frames = Vec::with_capacity(steps.len());
    for step in steps {
        let label = step.get("label")?.as_str()?;
        let text = step.get("text")?.as_str()?;
        let next = texts.len();
        let id = *texts.entry(text).or_insert(next);
        if refs.is_none() && !identities.insert((label, id)) {
            return None;
        }
        frames.push(json!([label, id]));
    }
    let mut request = json!({"frames": frames, "limit": limit, "late_limit": late_limit});
    if let Some(raw) = refs {
        request["row_refs"] = raw.clone();
    }
    let mut selected = screenshot_sample::sample(request.as_object()?)?;
    let key = if refs.is_some() {
        "selected"
    } else {
        "indices"
    };
    let mut indices: Vec<usize> = serde_json::from_value(selected.get_mut(key)?.take()).ok()?;
    indices.truncate(limit as usize);
    Some(indices)
}

#[test]
fn long_view_shares_excerpts_without_merging_distinct_late_steps() {
    let mut steps = vec![json!({"label":"late-x","seconds":1,"text":{"excerpt":0}}); 1025];
    steps[0]["text"] = json!("x".repeat(64));
    let mut ids = vec![1; 1025];
    ids[1024] = 2;
    let mut data = json!({"steps":steps,"samples":[],"include_images":true,"limit":16,
        "late_limit":5,"text_ids":ids,"row_refs":(0..1025).collect::<Vec<_>>()});
    let answer = prepare(data.as_object().unwrap()).unwrap();
    assert_eq!(answer["indices"], json!([0, 1024]));
    assert_eq!(
        answer["text"].as_str().unwrap().matches("- late-x").count(),
        1025
    );
    data["steps"][1]["text"] = json!({"excerpt":2});
    assert!(prepare(data.as_object().unwrap()).is_none());
}
