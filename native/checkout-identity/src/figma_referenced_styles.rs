//! owner: referenced Figma style sampling and catalog assembly; allowed imports:
//! ordered JSON, paint, text style, effect projection, node IDs and std
//! collections; forbidden imports: I/O and providers; callers/tests: FigmaProcess
//! and referenced-style parity fixtures; verification: sampling, dedup, order.
use super::{effect_projection, paint::Paint, target::Target, text_style};
use crate::python_json::{Number, Object, PythonJson, Value};
use std::collections::{HashMap, HashSet};

fn paint_fields(style_field: &str) -> &'static [&'static str] {
    match style_field.to_lowercase().as_str() {
        "fill" | "fills" => &["fills"],
        "stroke" | "strokes" => &["strokes"],
        "background" | "backgroundcolor" => &["background", "backgroundColor"],
        _ => &["fills", "strokes", "background", "backgroundColor"],
    }
}

fn collect_paint_sample(node: &Value, field_name: &str) -> Option<Option<Object>> {
    let mut hexes = Vec::new();
    let mut gradients = Vec::new();
    for &field in paint_fields(field_name) {
        match &node[field] {
            Value::Array(paints) => {
                for paint in paints.iter().filter(|p| p.is_object()) {
                    if matches!(paint["visible"], Value::Bool(false)) {
                        continue;
                    }
                    if paint["type"].as_str() == Some("SOLID") {
                        if let Some(hex) = Paint::solid(&paint["color"], &paint["opacity"])? {
                            if !(hex.len() == 9 && hex.ends_with("00")) {
                                hexes.push(Value::String(hex));
                            }
                        }
                    }
                    if let Some(gradient) = Paint::gradient(paint)? {
                        gradients.push(gradient);
                    }
                }
            }
            Value::Object(_) if field == "backgroundColor" => {
                let color = &node[field];
                if let Some(hex) = Paint::solid(color, &Value::Null)? {
                    if !(hex.len() == 9 && hex.ends_with("00")) {
                        hexes.push(Value::String(hex));
                    }
                }
            }
            _ => {}
        }
    }
    if hexes.is_empty() && gradients.is_empty() {
        return Some(None);
    }
    let mut sample = Object::new();
    if !hexes.is_empty() {
        sample.insert("hexValues".into(), Value::Array(hexes));
    }
    if !gradients.is_empty() {
        sample.insert("gradientValues".into(), Value::Array(gradients));
    }
    Some(Some(sample))
}

fn sample_roots(input: &Value) -> Option<Vec<&Value>> {
    match (input.get("documents"), input.get("styleSources")) {
        (Some(documents), None) => {
            Some(documents.as_object()?.iter().map(|(_, doc)| doc).collect())
        }
        (None, Some(sources)) => {
            let sources = sources.as_array()?;
            if sources.len() > 32000 {
                return None;
            }
            // A repeated source cannot supply a different first usable sample.
            // Paint observations validate slot order and yield each template once.
            Paint::observations(sources)?
                .map(|(node, _)| {
                    node["styles"].as_object()?;
                    node.get("children").is_none().then_some(node)
                })
                .collect()
        }
        _ => None,
    }
}

fn sample(node: &Value, field_name: &str, kind: &str) -> Option<Option<Object>> {
    match kind {
        "FILL" => return collect_paint_sample(node, field_name),
        "TEXT" if PythonJson::truthy(&node["style"]) => {
            let style = node["style"].as_object()?;
            if style.get("fontFamily").is_some_and(PythonJson::truthy) {
                return Some(Some(text_style::project(style, None)?));
            }
        }
        "EFFECT" if PythonJson::truthy(&node["effects"]) => {
            let mut effects = Vec::new();
            for effect in Paint::items(&node["effects"])? {
                if effect.is_object() && !matches!(effect["visible"], Value::Bool(false)) {
                    effects.push(Value::Object(effect_projection::project(effect)?));
                }
            }
            if !effects.is_empty() {
                let mut result = Object::new();
                result.insert("effects".into(), Value::Array(effects));
                return Some(Some(result));
            }
        }
        _ => {}
    }
    Some(None)
}

fn slot_samples(file_styles: &Object, slots: &Value) -> Option<HashMap<String, Object>> {
    let [Value::Array(templates), Value::Array(uses)] = slots.as_array()?.as_slice() else {
        return None;
    };
    if templates.len() >= uses.len() || uses.len() > 32000 / 3 {
        return None;
    }
    let mut costs = Vec::new();
    let mut cache = HashMap::new();
    let mut samples = HashMap::new();
    let mut input_left = 1024usize * 1024;
    let mut output_left = 1024usize * 1024;
    for binding in uses {
        let [Value::Number(Number::Integer(index)), Value::Object(fields)] =
            binding.as_array()?.as_slice()
        else {
            return None;
        };
        let index = index.parse::<usize>().ok()?;
        let node = templates.get(index)?;
        if index == costs.len() {
            if !node.is_object() || node.get("children").is_some() || node.get("styles").is_some() {
                return None;
            }
            costs.push(PythonJson::render(node, false, false)?.len());
        }
        input_left = input_left.checked_sub(*costs.get(index)?)?;
        for (field, raw) in fields.iter() {
            let Some(raw) = raw.as_str() else { continue };
            let id = Target::offline_id(raw)?;
            if samples.contains_key(&id) {
                continue;
            }
            let Some(meta) = file_styles.get(&id) else {
                continue;
            };
            let Some(kind) = meta.as_object()?.get("styleType").and_then(Value::as_str) else {
                continue;
            };
            // Only paint projections depend on the field selector.
            let fields = match kind {
                "FILL" => paint_fields(field),
                "TEXT" | "EFFECT" => &[][..],
                _ => continue,
            };
            let key = (index, kind, fields);
            let entry = match cache.entry(key) {
                std::collections::hash_map::Entry::Occupied(found) => found.into_mut(),
                std::collections::hash_map::Entry::Vacant(slot) => {
                    let projected = sample(node, field, kind)?;
                    let cost = match &projected {
                        Some(row) => {
                            PythonJson::render(&Value::Object(row.clone()), false, false)?.len()
                        }
                        None => 0,
                    };
                    slot.insert((projected, cost))
                }
            };
            if let (Some(value), cost) = entry {
                output_left = output_left.checked_sub(*cost)?;
                samples.insert(id, value.clone());
            }
        }
    }
    (costs.len() == templates.len()).then_some(samples)
}

fn collect_samples(file_styles: &Object, input: &Value) -> Option<HashMap<String, Object>> {
    if let Some(slots) = input.get("styleSlots") {
        if input.as_object()?.iter().count() != 2 {
            return None;
        }
        return slot_samples(file_styles, slots);
    }
    let mut samples: HashMap<String, Object> = HashMap::new();
    for document in sample_roots(input)? {
        let mut stack = vec![document];
        while let Some(node) = stack.pop() {
            if !node.is_object() {
                continue;
            }
            match &node["children"] {
                Value::Array(children) => stack.extend(children.iter().rev()),
                // iter_nodes ignores characters and dictionary keys.
                Value::String(_) | Value::Object(_) => {}
                other if !PythonJson::truthy(other) => {}
                _ => return None,
            }
            let Some(refs) = node["styles"].as_object() else {
                continue;
            };
            for (field_name, raw_id) in refs.iter() {
                let Some(raw_id) = raw_id.as_str() else {
                    continue;
                };
                let style_id = Target::offline_id(raw_id)?;
                if samples.contains_key(&style_id) {
                    continue;
                }
                let Some(meta) = file_styles.get(style_id.as_str()) else {
                    continue;
                };
                if let Some(kind) = meta.as_object()?.get("styleType").and_then(Value::as_str) {
                    if let Some(value) = sample(node, field_name, kind)? {
                        samples.insert(style_id, value);
                    }
                }
            }
        }
    }
    Some(samples)
}

pub(super) fn build(text: &str) -> Option<serde_json::Value> {
    let input = PythonJson::parse(text)?;
    let file_styles = input["file_styles"].as_object()?;
    let samples = collect_samples(file_styles, &input)?;

    let mut ordered = Vec::new();
    for (position, (raw_id, metadata)) in file_styles.iter().enumerate() {
        let meta = metadata.as_object()?;
        let field = |k| meta.get(k).map_or(Some(""), Value::as_str);
        let norm_id = Target::offline_id(raw_id)?;
        let unobserved = !samples.contains_key(&norm_id);
        ordered.push((field("name")?, unobserved, position, norm_id, meta));
    }
    ordered.sort_by_key(|row| (row.0, row.1, row.2));

    let mut seen_keys = HashSet::new();
    let mut seen_names = HashSet::new();
    let mut color_styles = Vec::new();
    let mut text_styles = Vec::new();
    let mut effect_styles = Vec::new();

    for (name, _, _, style_id, meta) in ordered {
        let key = meta.get("key").map_or(Some(""), Value::as_str)?;
        if !key.is_empty() && !seen_keys.insert(key) {
            continue;
        }
        let kind = meta.get("styleType").map_or(Some(""), Value::as_str)?;
        if !name.is_empty() && !seen_names.insert((kind, name)) {
            continue;
        }
        let mut entry = Object::new();
        entry.insert("nodeId".into(), Value::String(style_id.clone()));
        entry.insert("key".into(), Value::String(key.to_owned()));
        entry.insert("name".into(), Value::String(name.to_owned()));
        entry.insert(
            "remote".into(),
            meta.get("remote").cloned().unwrap_or(Value::Bool(false)),
        );
        let sample = samples.get(&style_id);
        match kind {
            "FILL" => {
                let hex_values = sample
                    .and_then(|s| s.get("hexValues"))
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let gradients = sample
                    .and_then(|s| s.get("gradientValues"))
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                entry.insert(
                    "hex".into(),
                    hex_values.first().cloned().unwrap_or(Value::Null),
                );
                entry.insert(
                    "gradient".into(),
                    gradients.first().cloned().unwrap_or(Value::Null),
                );
                entry.insert("hexValues".into(), Value::Array(hex_values));
                entry.insert("gradientValues".into(), Value::Array(gradients));
                color_styles.push(Value::Object(entry));
            }
            "TEXT" => {
                if let Some(sample) = sample {
                    for (k, v) in sample.iter() {
                        entry.insert(k.clone(), v.clone());
                    }
                }
                text_styles.push(Value::Object(entry));
            }
            "EFFECT" => {
                let effects = sample
                    .and_then(|s| s.get("effects"))
                    .cloned()
                    .unwrap_or_else(|| Value::Array(Vec::new()));
                entry.insert("effects".into(), effects);
                effect_styles.push(Value::Object(entry));
            }
            _ => {}
        }
    }

    let mut catalogs = Object::new();
    catalogs.insert("colorStyles".into(), Value::Array(color_styles));
    catalogs.insert("textStyles".into(), Value::Array(text_styles));
    catalogs.insert("effectStyles".into(), Value::Array(effect_styles));
    let rendered = PythonJson::render(&Value::Object(catalogs), false, false)?;
    if rendered.len() > 1024 * 1024 - 64 {
        return None;
    }
    Some(serde_json::json!({"catalogs_json": rendered}))
}

#[cfg(test)]
#[path = "figma_referenced_styles_tests.rs"]
mod tests;
