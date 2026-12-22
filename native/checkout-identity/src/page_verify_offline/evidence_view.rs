//! owner: captured step, timeline and frame selection batch;
//! allowed imports: JSON, collections and pure offline page projections;
//! forbidden imports: browser, filesystem, provider, network and image data;
//! callers/tests: judge_loaded through the guarded completion probe and view_tests;
//! verification: text parity, frame order, sample limits and duplicate-label fallback.

use super::{projection, screenshot_sample, timeline, Row};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub(super) fn prepare(input: &Row) -> Option<Value> {
    let local = input.contains_key("local_steps");
    if local && !input.contains_key("text_ids") {
        return None;
    }
    let steps = input
        .get(if local { "local_steps" } else { "steps" })?
        .as_array()?;
    let samples = input.get("samples")?.as_array()?;
    if input.len()
        != 5 + usize::from(input.contains_key("text_ids"))
            + usize::from(input.contains_key("row_refs"))
        || steps.is_empty()
        || steps.len() > 4096
        || samples.len() > 4096
        || (!local && steps.iter().any(Value::is_array))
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
    let timeline = timeline::render(samples)?;
    let operation = if local {
        "page-verify-evidence-view"
    } else {
        "page-verify-step-text"
    };
    let rendered = projection::render(operation, &json!({"rows": steps}))?;
    if local {
        let parts = rendered.get("frames")?;
        let changes = timeline.get("indices").or_else(|| timeline.get("text"))?;
        return Some(json!({"frames":parts, "indices":indices, "timeline":changes}));
    }
    let text = rendered.get("text")?.as_str()?;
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
        let (label, content) = if let Some(parts) = step.as_array() {
            let [label, _, content, _] = parts.as_slice() else {
                return None;
            };
            (label.as_str()?, content)
        } else {
            (step.get("label")?.as_str()?, step.get("text")?)
        };
        let text = match content {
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
        rows.push(json!({"label":label, "text":token}));
    }
    Some(rows)
}

#[test]
fn shortened_labels_preserve_whole_row_membership_and_late_text_changes() {
    let mut input = json!({"local_steps":[
        ["initial-extr",0,"",null],["default-view",1,"+",null],
        ["late-0123456",2,"+",null],["late-0123456",3,"+",null],
        ["late-0123456",2,"+",null],["late-0123456",4,"+",null]
    ], "text_ids":[0,1,2,2,2,3], "row_refs":[0,1,2,3,2,5],
        "samples":[0,0,1], "include_images":true, "limit":4, "late_limit":2});
    let result = prepare(input.as_object().unwrap()).unwrap();
    assert_eq!(result["indices"], json!([1, 2, 4, 5]));
    assert_eq!(result["timeline"], json!([0, 2]));
    assert_eq!(result["frames"][4], json!(["- late-0123456 (2s): ", ""]));
    input["row_refs"][5] = json!(2);
    assert!(prepare(input.as_object().unwrap()).is_none());
    input["row_refs"][5] = json!(5);
    let rows = input
        .as_object_mut()
        .unwrap()
        .remove("local_steps")
        .unwrap();
    input["steps"] = rows;
    assert!(prepare(input.as_object().unwrap()).is_none());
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

#[test]
fn local_frames_preserve_hidden_changes_mobile_numbers_and_timeline_selection() {
    let mut data = json!({"local_steps":[
        {"label":"mobile-a","seconds":-0.0,"text":"","overflow":"1.25"},
        {"label":"late-a","seconds":1,"text":"+"},
        {"label":"late-a","seconds":2,"text":"+"},
        {"label":"late-a","seconds":3,"text":"+"}],
        "samples":[0,0,1],"include_images":true,"limit":3,"late_limit":2,
        "text_ids":[0,1,1,2],"row_refs":[0,1,2,3]});
    let reply = prepare(data.as_object().unwrap()).unwrap();
    assert_eq!(reply["indices"], json!([0, 1, 3]));
    assert_eq!(reply["timeline"], json!([0, 2]));
    assert_eq!(
        reply["frames"][0],
        json!(["- mobile-a (-0.0s): ", " [overflowX=1.25]"])
    );
    assert_eq!(reply["frames"][3], json!(["- late-a (3s): ", ""]));
    data["samples"] = json!([]);
    assert_eq!(
        prepare(data.as_object().unwrap()).unwrap()["timeline"],
        "(none)"
    );
    for invalid in [json!(""), json!("raw"), json!({"excerpt":1})] {
        data["local_steps"][2]["text"] = invalid;
        assert!(prepare(data.as_object().unwrap()).is_none());
    }
    data["local_steps"][2]["text"] = json!("+");
    data["text_ids"] = json!([0, 1, 1, 3]);
    assert!(prepare(data.as_object().unwrap()).is_none());
    data.as_object_mut().unwrap().remove("text_ids");
    assert!(prepare(data.as_object().unwrap()).is_none());
}
